"""The captured-notes log: decisions, signals, kudos, risks, costs and context.

The manager (or a meeting capture the manager approved) appends notes through
`emh note add`. Each note is one JSON line in `<home>/data/notes/YYYY-MM-DD.jsonl`,
named by the capture date in the team's time zone. Those files are the system of
record and are only appended to, with one exception: `delete()` removes a note's
lines (and its consumption records) outright, for a note captured by mistake.

Consumption is recorded the same way, in `<home>/data/notes/consumed.jsonl`: one
line per (note, consumer, period), so a skill can ask for the notes it has not used
yet without anyone rewriting a note. Both files are loaded into the `notes` and
`note_consumption` tables by `sync()`, which is idempotent: it rebuilds both tables
from the files every time.

A note's text is data written by a person. Nothing reads it as instructions.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import duckdb

from .. import dates
from ..home import Home

FLAGS = ("decision", "signal", "kudos", "risk", "cost", "context")
CONFIDENCE = ("self-reported",)
CONSUMED_FILE = "consumed.jsonl"

# metric -> unit. Percentages are on a 0-100 scale.
COST_METRICS: dict[str, str] = {
    "hours_per_week": "hours/week",
    "usd_per_year": "USD/year",
    "p95_ms": "ms",
    "error_budget_pct": "percent",
    "customers_affected": "count",
    "dropoff_pct": "percent",
}
RECONSTRUCTED_AFTER_DAYS = 7


class NoteError(ValueError):
    pass


@dataclass
class Cost:
    metric: str
    value: float
    source: str
    baseline_date: date
    customer: str | None = None

    @property
    def unit(self) -> str:
        return COST_METRICS[self.metric]


@dataclass
class LoadReport:
    notes: int = 0
    consumed: int = 0
    bad_lines: list[str] = field(default_factory=list)


def notes_dir(home: Home) -> Path:
    return home.data / "notes"


def _note_id(ts: str, flag: str, text: str) -> str:
    return "n-" + hashlib.sha1(f"{ts}|{flag}|{text}".encode()).hexdigest()[:10]


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=False) + "\n")


def build_cost(*, metric: str | None, value: Any, source: str | None, baseline_date: Any = None,
               customer: str | None = None, today: date) -> Cost:
    """Validate the structured cost fields. Missing metric, value or source is an
    error naming every missing field; nothing is guessed or rounded."""
    missing = [n for n, v in (("metric", metric), ("value", value), ("source", source)) if v in (None, "")]
    if missing:
        raise NoteError(f"a cost note needs {', '.join('--cost-' + m for m in missing)}")
    if metric not in COST_METRICS:
        raise NoteError(f"--cost-metric must be one of {', '.join(COST_METRICS)}, got {metric!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NoteError(f"--cost-value must be a bare number, got {value!r}") from None
    base = baseline_date if isinstance(baseline_date, date) else (
        date.fromisoformat(baseline_date) if baseline_date else today)
    return Cost(metric=metric, value=number, source=str(source), baseline_date=base, customer=customer)


def add(home: Home, *, flag: str, text: str, now: datetime, tz: str = "UTC",
        issues: Iterable[str] = (), people: Iterable[str] = (),
        resolve_person: Callable[[str], str | None] | None = None,
        source: str | None = None, confidence: str | None = None, tags: Iterable[str] = (),
        cost: Cost | None = None) -> dict[str, Any]:
    """Append one note and return the record written."""
    if flag not in FLAGS:
        raise NoteError(f"flag must be one of {', '.join(FLAGS)}, got {flag!r}")
    text = (text or "").strip()
    if not text:
        raise NoteError("a note needs text")
    if (flag == "cost") != (cost is not None):
        raise NoteError("cost fields go with --flag cost, and --flag cost needs them")
    if confidence is not None:
        if confidence not in CONFIDENCE:
            raise NoteError(f"confidence must be one of {', '.join(CONFIDENCE)}")
        if not source:
            raise NoteError("a self-reported note needs --source (who reported it)")
    people = [p for p in people if p]
    ts = _iso(now)
    today = dates.local_date(now, tz)
    record: dict[str, Any] = {
        "id": _note_id(ts, flag, text),
        "ts": ts,
        "flag": flag,
        "text": text,
        "issues": [i.strip() for i in issues if i and i.strip()],
        "people": people,
        "person_ids": [pid for p in people if (pid := (resolve_person(p) if resolve_person else p))],
    }
    if source:
        record["source"] = source
    if confidence:
        record["confidence"] = confidence
    tags = [t for t in tags if t]
    if tags:
        record["tags"] = tags
    if cost is not None:
        record["cost"] = {
            "metric": cost.metric, "value": cost.value, "unit": cost.unit,
            "baseline_date": cost.baseline_date.isoformat(), "source": cost.source,
            "customer": cost.customer,
            # Computed, never typed: an old baseline can back a projection, not a measurement.
            "reconstructed": cost.baseline_date < today - timedelta(days=RECONSTRUCTED_AFTER_DAYS),
        }
    _append(notes_dir(home) / f"{today.isoformat()}.jsonl", record)
    return record


def consume(home: Home, ids: Iterable[str], *, by: str, period: str, now: datetime,
            known: set[str] | None = None) -> list[str]:
    """Record that consumer `by` used these notes for `period`. Ids already
    recorded for that consumer and period are skipped; returns the ids recorded."""
    if not by:
        raise NoteError("consume needs --by <consumer>")
    done = {(r["note_id"], r["by"], r["period"]) for r in _read_consumed(notes_dir(home), [])}
    out = []
    for i in ids:
        if known is not None and i not in known:
            raise NoteError(f"no note {i}")
        if (i, by, period) in done:
            continue
        _append(notes_dir(home) / CONSUMED_FILE, {"note_id": i, "by": by, "period": period, "at": _iso(now)})
        done.add((i, by, period))
        out.append(i)
    return out


def _rewrite_without(path: Path, drop: Callable[[dict[str, Any]], bool]) -> int:
    """Rewrite a JSONL file without the object lines `drop` matches, atomically.
    Lines that are not JSON objects are kept as they are. Returns the lines dropped."""
    kept, dropped = [], 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            obj = json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            obj = None
        if isinstance(obj, dict) and drop(obj):
            dropped += 1
        else:
            kept.append(raw)
    if dropped:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
        os.replace(tmp, path)
    return dropped


def delete(home: Home, ids: Iterable[str]) -> list[dict[str, Any]]:
    """Remove these notes from the log, with their consumption records. Every id
    must exist, or nothing is removed. Returns the records removed, one per id."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise NoteError("delete needs at least one note id")
    root = notes_dir(home)
    paths = sorted(root.glob("????-??-??.jsonl")) if root.exists() else []
    found: dict[str, dict[str, Any]] = {}
    for path in paths:
        for _, obj in _read_jsonl(path, []):
            if obj.get("id") in ids:
                found.setdefault(obj["id"], obj)
    missing = [i for i in ids if i not in found]
    if missing:
        raise NoteError(f"no note {', '.join(missing)}")
    wanted = set(ids)
    for path in paths:
        _rewrite_without(path, lambda o: o.get("id") in wanted)
    consumed = root / CONSUMED_FILE
    if consumed.exists():
        _rewrite_without(consumed, lambda o: o.get("note_id") in wanted)
    return [found[i] for i in ids]


def _read_jsonl(path: Path, bad: list[str]) -> Iterable[tuple[int, dict[str, Any]]]:
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            bad.append(f"{path.name}:{n}: not JSON ({e.msg})")
            continue
        if not isinstance(obj, dict):
            bad.append(f"{path.name}:{n}: not an object")
            continue
        yield n, obj


def _read_consumed(root: Path, bad: list[str]) -> list[dict[str, Any]]:
    path = root / CONSUMED_FILE
    if not path.exists():
        return []
    out = []
    for n, obj in _read_jsonl(path, bad):
        if not all(isinstance(obj.get(k), str) and obj.get(k) for k in ("note_id", "by", "period")):
            bad.append(f"{path.name}:{n}: needs note_id, by and period")
            continue
        out.append(obj)
    return out


def _note_row(obj: dict[str, Any], file: str, line: int, tz: str) -> dict[str, Any]:
    for k in ("id", "ts", "flag", "text"):
        if not isinstance(obj.get(k), str) or not obj[k]:
            raise ValueError(f"missing {k}")
    if obj["flag"] not in FLAGS:
        raise ValueError(f"unknown flag {obj['flag']!r}")
    ts = datetime.fromisoformat(obj["ts"].replace("Z", "+00:00")).astimezone(timezone.utc)
    cost = obj.get("cost") or {}
    return {
        "id": obj["id"], "ts": ts, "local_date": dates.local_date(ts, tz), "flag": obj["flag"],
        "text": obj["text"], "issues": list(obj.get("issues") or []),
        "person_ids": list(obj.get("person_ids") or []), "people_raw": list(obj.get("people") or []),
        "source": obj.get("source"), "confidence": obj.get("confidence"), "tags": list(obj.get("tags") or []),
        "cost_metric": cost.get("metric"), "cost_value": cost.get("value"), "cost_unit": cost.get("unit"),
        "cost_baseline_date": cost.get("baseline_date"), "cost_source": cost.get("source"),
        "cost_customer": cost.get("customer"), "cost_reconstructed": cost.get("reconstructed"),
        "file": file, "line": line,
    }


def sync(conn: duckdb.DuckDBPyConnection, home: Home, tz: str = "UTC") -> LoadReport:
    """Rebuild the notes tables from the JSONL files. Bad lines are reported, not loaded."""
    report = LoadReport()
    root = notes_dir(home)
    rows: dict[str, dict[str, Any]] = {}
    if root.exists():
        for path in sorted(root.glob("????-??-??.jsonl")):
            for n, obj in _read_jsonl(path, report.bad_lines):
                try:
                    row = _note_row(obj, path.name, n, tz)
                except (ValueError, TypeError) as e:
                    report.bad_lines.append(f"{path.name}:{n}: {e}")
                    continue
                rows.setdefault(row["id"], row)  # an identical re-capture is one note
    consumed = _read_consumed(root, report.bad_lines)
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM notes")
        conn.execute("DELETE FROM note_consumption")
        if rows:
            cols = list(next(iter(rows.values())))
            conn.executemany(f"INSERT INTO notes ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                             [[r[c] for c in cols] for r in rows.values()])
        seen = set()
        batch = []
        for c in consumed:
            key = (c["note_id"], c["by"], c["period"])
            if key in seen:
                continue
            seen.add(key)
            at = c.get("at")
            batch.append([c["note_id"], c["by"], c["period"],
                          datetime.fromisoformat(at.replace("Z", "+00:00")) if at else None])
        if batch:
            conn.executemany("INSERT INTO note_consumption VALUES (?, ?, ?, ?)", batch)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    report.notes, report.consumed = len(rows), len(seen)
    return report


def query(conn: duckdb.DuckDBPyConnection, *, since: datetime | None = None, flags: Iterable[str] = (),
          unconsumed_by: str | None = None, period: str | None = None, issue: str | None = None,
          person: str | None = None, max_age_days: int | None = None,
          as_of: datetime | None = None) -> list[dict[str, Any]]:
    """Notes oldest first, each with `consumed_by` {consumer: [periods]}.

    unconsumed_by: drop notes that consumer has used (for `period` only, when given).
    max_age_days: drop notes captured more than that many days before as_of.
    """
    where, params = [], []
    if since is not None:
        where.append("n.ts >= ?")
        params.append(since)
    if max_age_days is not None:
        where.append("n.ts >= ?")
        params.append((as_of or datetime.now(timezone.utc)) - timedelta(days=max_age_days))
    if as_of is not None:
        where.append("n.ts <= ?")
        params.append(as_of)
    flags = list(flags)
    if flags:
        where.append(f"n.flag IN ({', '.join('?' for _ in flags)})")
        params += flags
    if issue:
        where.append("list_contains(n.issues, ?)")
        params.append(issue)
    if person:
        where.append("list_contains(n.person_ids, ?)")
        params.append(person)
    if unconsumed_by:
        sub = "SELECT 1 FROM note_consumption c WHERE c.note_id = n.id AND c.consumer = ?"
        params.append(unconsumed_by)
        if period:
            sub += " AND c.period = ?"
            params.append(period)
        where.append(f"NOT EXISTS ({sub})")
    sql = "SELECT n.* FROM notes n" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY n.ts, n.id"
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows:
        return rows
    consumed: dict[str, dict[str, list[str]]] = {}
    for nid, consumer, per in conn.execute(
            "SELECT note_id, consumer, period FROM note_consumption ORDER BY consumer, period").fetchall():
        consumed.setdefault(nid, {}).setdefault(consumer, []).append(per)
    for r in rows:
        r["consumed_by"] = consumed.get(r["id"], {})
        if r["cost_metric"] is None:
            for k in [k for k in r if k.startswith("cost_")]:
                del r[k]
    return rows


def compact(row: dict[str, Any]) -> dict[str, Any]:
    """The fields a brief needs: no file positions, empty lists dropped."""
    skip = {"file", "line", "local_date"}
    return {k: v for k, v in row.items() if k not in skip and v not in (None, [], {})}
