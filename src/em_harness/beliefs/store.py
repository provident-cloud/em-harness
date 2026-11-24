"""Typed beliefs: risks, commitments, predictions, baselines and team state.

A belief is something the manager holds true about the team until evidence says
otherwise. Each one is a row with a source, a creation time, an optional review
date and an optional expiry, and a status that starts at `open`. Context builders
read only open, unexpired rows unless asked otherwise, so a stale belief drops
out of every brief by itself instead of being repeated forever.

The rules per type live in `TYPES`, so the CLI, validation and tests share one
definition.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any, Callable

import duckdb

from ..storage import db

COMMON = ("id", "status", "source", "created_at", "review_by", "expires_at", "resolved_at", "resolution")
OPEN = "open"
EXPIRED = "expired"


class BeliefError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    kind: str = "text"            # text | date | float | bool | member
    required: bool = False
    choices: tuple[str, ...] = ()
    help: str = ""


@dataclass(frozen=True)
class BeliefType:
    name: str
    table: str
    prefix: str
    fields: tuple[Field, ...]
    resolved: tuple[str, ...]     # terminal statuses `resolve` may set
    supersede_on: tuple[str, ...] = ()  # a new open row with equal values closes older ones
    summary_field: str = "title"

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


TYPES: dict[str, BeliefType] = {t.name: t for t in (
    BeliefType(
        "risk", "risks", "risk",
        (
            Field("title", required=True),
            Field("detail"),
            Field("severity", choices=("low", "medium", "high", "critical"), help="default medium"),
            Field("likelihood", choices=("low", "medium", "high")),
            Field("subject", help="work item key, project, person or system"),
            Field("owner_id", "member"),
        ),
        resolved=("mitigated", "accepted", "closed"),
    ),
    BeliefType(
        "commitment", "commitments", "cmt",
        (
            Field("title", required=True),
            Field("stakeholder", help="who it was promised to"),
            Field("owner_id", "member"),
            Field("due_date", "date"),
            Field("subject"),
        ),
        resolved=("kept", "missed", "dropped"),
    ),
    BeliefType(
        "prediction", "predictions", "pred",
        (
            Field("statement", required=True),
            Field("probability", "float", required=True, help="0-1, chance the statement comes true"),
            Field("subject"),
            Field("resolve_by", "date"),
        ),
        resolved=("resolved",),
        summary_field="statement",
    ),
    BeliefType(
        "baseline", "baselines", "base",
        (
            Field("key", required=True, help="metric key"),
            Field("method", choices=("mean_std", "median_mad", "manual"), help="default manual"),
            Field("center", "float", required=True),
            Field("spread", "float"),
            Field("n", "float"),
            Field("unit"),
            Field("window_days", "float"),
        ),
        resolved=("superseded", "closed"),
        supersede_on=("key",),
        summary_field="key",
    ),
    BeliefType(
        "team_state", "team_state", "state",
        (
            Field("aspect", required=True, help="e.g. focus, time_off, load"),
            Field("value", required=True),
            Field("member_id", "member", help="omit for the whole team"),
        ),
        resolved=("superseded", "closed"),
        supersede_on=("member_id", "aspect"),
        summary_field="value",
    ),
)}

DEFAULTS = {"risk": {"severity": "medium"}, "baseline": {"method": "manual"}}
_INT_COLUMNS = {"n", "window_days"}


def get_type(name: str) -> BeliefType:
    try:
        return TYPES[name]
    except KeyError:
        raise BeliefError(f"unknown belief type {name!r} (known: {', '.join(TYPES)})") from None


def _coerce(f: Field, value: Any, resolve_member: Callable[[str], str | None] | None) -> Any:
    if value is None:
        return None
    if f.kind == "date":
        return value if isinstance(value, dt.date) else dt.date.fromisoformat(str(value))
    if f.kind == "float":
        v = float(value)
        if f.name == "probability" and not 0.0 <= v <= 1.0:
            raise BeliefError("probability must be between 0 and 1")
        return int(v) if f.name in _INT_COLUMNS else v
    if f.kind == "bool":
        return bool(value)
    if f.kind == "member":
        if resolve_member is None:
            return str(value)
        resolved = resolve_member(str(value))
        if resolved is None:
            raise BeliefError(f"{f.name}: {value!r} is not on the roster")
        return resolved
    text = str(value)
    if f.choices and text not in f.choices:
        raise BeliefError(f"{f.name} must be one of {', '.join(f.choices)}, got {text!r}")
    return text


def _next_id(conn: duckdb.DuckDBPyConnection, t: BeliefType) -> str:
    rows = conn.execute(f"SELECT id FROM {t.table} WHERE id LIKE ?", [f"{t.prefix}-%"]).fetchall()
    nums = [int(m.group(1)) for (i,) in rows if (m := re.fullmatch(rf"{t.prefix}-(\d+)", i))]
    return f"{t.prefix}-{max(nums, default=0) + 1}"


def _as_ts(value: Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time(), tzinfo=dt.timezone.utc)
    return _as_ts(dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")))


def add(conn: duckdb.DuckDBPyConnection, type_name: str, values: dict[str, Any], *,
        source: str = "manual", now: dt.datetime | None = None, review_by: Any = None,
        expires_at: Any = None, resolve_member: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Insert one belief and return it. Unknown or missing fields raise BeliefError."""
    t = get_type(type_name)
    now = now or db.utcnow()
    unknown = set(values) - {f.name for f in t.fields}
    if unknown:
        raise BeliefError(f"{t.name} has no field(s) {', '.join(sorted(unknown))}")
    row: dict[str, Any] = dict(DEFAULTS.get(t.name, {}))
    for f in t.fields:
        if values.get(f.name) is not None:
            row[f.name] = _coerce(f, values[f.name], resolve_member)
        elif f.required:
            raise BeliefError(f"{t.name} needs {f.name}")
    if not source:
        raise BeliefError("a belief needs a source")
    review = review_by if review_by is None or isinstance(review_by, dt.date) else dt.date.fromisoformat(str(review_by))
    row.update(id=_next_id(conn, t), status=OPEN, source=source, created_at=now,
               review_by=review, expires_at=_as_ts(expires_at))
    if t.supersede_on:
        where = " AND ".join(f"{c} IS NOT DISTINCT FROM ?" for c in t.supersede_on)
        conn.execute(
            f"UPDATE {t.table} SET status = 'superseded', resolved_at = ?, resolution = ? "
            f"WHERE status = 'open' AND {where}",
            [now, f"superseded by {row['id']}", *[row.get(c) for c in t.supersede_on]],
        )
    cols = list(row)
    conn.execute(f"INSERT INTO {t.table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                 [row[c] for c in cols])
    return get(conn, row["id"])


def _type_of(belief_id: str) -> BeliefType:
    prefix = belief_id.rsplit("-", 1)[0]
    for t in TYPES.values():
        if t.prefix == prefix:
            return t
    raise BeliefError(f"{belief_id!r} is not a belief id (prefixes: {', '.join(t.prefix for t in TYPES.values())})")


def _rows(cur: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def get(conn: duckdb.DuckDBPyConnection, belief_id: str) -> dict[str, Any]:
    t = _type_of(belief_id)
    rows = _rows(conn.execute(f"SELECT * FROM {t.table} WHERE id = ?", [belief_id]))
    if not rows:
        raise BeliefError(f"no belief {belief_id}")
    return {"type": t.name, **rows[0]}


def is_live(row: dict[str, Any], as_of: dt.datetime) -> bool:
    return row["status"] == OPEN and (row["expires_at"] is None or row["expires_at"] > as_of)


def list_(conn: duckdb.DuckDBPyConnection, type_name: str | None = None, *, as_of: dt.datetime | None = None,
          status: str | None = None, include_expired: bool = False) -> list[dict[str, Any]]:
    """Beliefs, newest first. By default only open rows whose expiry has not
    passed (`live`); `status` or `include_expired` widen that. Each row gains
    `type`, `needs_review` (review_by reached) and `overdue` (a commitment past its
    due date, a prediction past resolve_by)."""
    as_of = as_of or db.utcnow()
    out: list[dict[str, Any]] = []
    for t in ([get_type(type_name)] if type_name else TYPES.values()):
        sql, params = f"SELECT * FROM {t.table}", []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        for r in _rows(conn.execute(sql + " ORDER BY created_at DESC, id DESC", params)):
            live = is_live(r, as_of)
            if not (status or include_expired) and not live:
                continue
            today = as_of.date()
            due = r.get("due_date") or r.get("resolve_by")
            out.append({"type": t.name, **r, "live": live,
                        "needs_review": live and r["review_by"] is not None and r["review_by"] <= today,
                        "overdue": live and due is not None and due < today})
    return out


def resolve(conn: duckdb.DuckDBPyConnection, belief_id: str, status: str, *, resolution: str | None = None,
            outcome: bool | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    """Close an open belief with one of its type's terminal statuses. A prediction
    resolves only with an outcome (True: it came true)."""
    t = _type_of(belief_id)
    row = get(conn, belief_id)
    if row["status"] != OPEN:
        raise BeliefError(f"{belief_id} is already {row['status']}")
    if status not in t.resolved:
        raise BeliefError(f"a {t.name} resolves as {', '.join(t.resolved)}, not {status!r}")
    sets, params = ["status = ?", "resolved_at = ?", "resolution = ?"], [status, now or db.utcnow(), resolution]
    if t.name == "prediction":
        if outcome is None:
            raise BeliefError("a prediction resolves with --outcome true|false")
        sets.append("outcome = ?")
        params.append(outcome)
    elif outcome is not None:
        raise BeliefError("--outcome applies to predictions only")
    conn.execute(f"UPDATE {t.table} SET {', '.join(sets)} WHERE id = ?", [*params, belief_id])
    return get(conn, belief_id)


def expire(conn: duckdb.DuckDBPyConnection, ids: list[str] | None = None, *,
           as_of: dt.datetime | None = None) -> list[str]:
    """Mark beliefs expired. With ids, those (if open). Without, every open row
    whose expires_at has passed. Returns the ids that changed."""
    as_of = as_of or db.utcnow()
    changed: list[str] = []
    if ids:
        for i in ids:
            t = _type_of(i)
            if get(conn, i)["status"] != OPEN:
                raise BeliefError(f"{i} is not open")
            conn.execute(f"UPDATE {t.table} SET status = 'expired', resolved_at = ?, resolution = "
                         f"coalesce(resolution, 'expired by hand') WHERE id = ?", [as_of, i])
            changed.append(i)
        return changed
    for t in TYPES.values():
        due = [r[0] for r in conn.execute(
            f"SELECT id FROM {t.table} WHERE status = 'open' AND expires_at IS NOT NULL AND expires_at <= ? "
            f"ORDER BY id", [as_of]).fetchall()]
        if due:
            conn.execute(f"UPDATE {t.table} SET status = 'expired', resolved_at = ?, "
                         f"resolution = coalesce(resolution, 'expiry passed') "
                         f"WHERE status = 'open' AND expires_at IS NOT NULL AND expires_at <= ?", [as_of, as_of])
            changed += due
    return changed
