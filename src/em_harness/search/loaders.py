"""Turn what the instance home holds into documents.

Each loader reads one kind of material and yields `Doc`s. Loaders only read: the
notes log and markdown files from disk, everything else from the store through a
read-only connection. A loader that cannot read its source raises; the indexer
records that kind as skipped and leaves its existing entries alone.

Layout read here (all under the instance home):

  data/notes/*.jsonl          the captured-notes log (consumption file excluded)
  data/briefs/**/*.md         briefs a skill wrote
  data/reports/**/*.md        reports and weekly posts a skill wrote
  private/one-on-one/**/*.md  1:1 notes (also *.txt); only with include_private
  store                       delegations, beliefs, weekly_snapshots (when present)
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from ..home import Home
from .documents import Doc, date_from_name, flatten, sections, windows

PUBLIC_KINDS = ("note", "delegation", "belief", "weekly", "brief", "report")
PRIVATE_KINDS = ("one-on-one",)
KINDS = PUBLIC_KINDS + PRIVATE_KINDS

DOC_DIRS = {"brief": ("data", "briefs"), "report": ("data", "reports")}
ONE_ON_ONE_DIR = ("private", "one-on-one")
NOTES_CONSUMED = "consumed.jsonl"

# belief table -> (title column, text columns)
BELIEF_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "risks": ("title", ("status", "severity", "likelihood", "subject", "owner_id", "detail", "review_by",
                        "resolution")),
    "commitments": ("title", ("status", "stakeholder", "owner_id", "due_date", "subject", "resolution")),
    "predictions": ("statement", ("status", "probability", "subject", "resolve_by", "outcome", "resolution")),
    "team_state": ("aspect", ("status", "member_id", "value", "resolution")),
}


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _markdown_docs(kind: str, root: Path, base: Path, size: int, overlap: int, *,
                   private: bool = False, patterns: tuple[str, ...] = ("*.md",)) -> Iterator[Doc]:
    if not root.is_dir():
        return
    files = sorted({p for pat in patterns for p in root.rglob(pat) if p.is_file()})
    for path in files:
        rel = path.relative_to(base).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        when = date_from_name(path.name) or datetime.fromtimestamp(path.stat().st_mtime).date()
        facets = {}
        if private:
            sub = path.relative_to(root).parts
            if len(sub) > 1:
                facets["person"] = sub[0]
        n = 0
        for heading, body in sections(text):
            for piece in windows(body, size, overlap):
                n += 1
                yield Doc(key=f"{kind}:{rel}#{n}", kind=kind, text=piece, ref=rel,
                          title=f"{path.stem}: {heading}" if heading else path.stem,
                          date=when, private=private, facets=dict(facets))


def load_notes(home: Home, **_: Any) -> Iterator[Doc]:
    root = home.data / "notes"
    if not root.is_dir():
        return
    for path in sorted(root.glob("*.jsonl")):
        if path.name == NOTES_CONSUMED:
            continue
        for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            try:
                obj = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or not obj.get("id") or not obj.get("text"):
                continue
            flag = obj.get("flag") or "note"
            extra = flatten(obj, ("issues", "people", "source", "confidence", "tags"))
            cost = obj.get("cost")
            if isinstance(cost, dict):
                extra += "\n" + flatten({f"cost_{k}": v for k, v in cost.items()})
            yield Doc(key=f"note:{obj['id']}", kind="note", text=f"[{flag}] {obj['text']}\n{extra}".strip(),
                      ref=f"data/notes/{path.name}:{line_no}", title=f"{flag} note",
                      date=_as_date(obj.get("ts")) or date_from_name(path.name),
                      facets={"flag": flag, "note_id": obj["id"]})


def _rows(conn: Any, sql: str) -> list[dict[str, Any]]:
    cur = conn.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _tables(conn: Any) -> set[str]:
    return {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def load_delegations(home: Home, conn: Any = None, **_: Any) -> Iterator[Doc]:
    if conn is None or "delegations" not in _tables(conn):
        return
    for r in _rows(conn, "SELECT * FROM delegations ORDER BY created_at"):
        who = r.get("assignee_id") or r.get("assignee_raw") or "someone"
        body = flatten(r, ("issue_key", "priority", "due_date", "status", "outcome", "close_note"))
        yield Doc(key=f"delegation:{r['id']}", kind="delegation", text=f"Delegated to {who}: {r['action']}\n{body}",
                  ref=f"delegations:{r['id']}", title=f"delegation {r['id']}", date=_as_date(r.get("created_at")),
                  facets={"status": r.get("status") or "", "person": who})


def load_beliefs(home: Home, conn: Any = None, **_: Any) -> Iterator[Doc]:
    if conn is None:
        return
    present = _tables(conn)
    for table, (title_col, cols) in BELIEF_TABLES.items():
        if table not in present:
            continue
        for r in _rows(conn, f"SELECT * FROM {table} ORDER BY created_at"):
            title = str(r.get(title_col) or r["id"])
            yield Doc(key=f"belief:{r['id']}", kind="belief", text=f"{title}\n{flatten(r, cols)}".strip(),
                      ref=f"{table}:{r['id']}", title=f"{table[:-1] if table.endswith('s') else table}: {title}",
                      date=_as_date(r.get("created_at")),
                      facets={"belief_type": table, "status": r.get("status") or ""})


def load_weekly(home: Home, conn: Any = None, **_: Any) -> Iterator[Doc]:
    """Weekly metric snapshots, one document per week when the table has a `week`
    column. The table is optional; a store without it yields nothing."""
    if conn is None or "weekly_snapshots" not in _tables(conn):
        return
    rows = _rows(conn, "SELECT * FROM weekly_snapshots")
    if not rows:
        return
    if "week" not in rows[0]:
        for i, r in enumerate(rows):
            yield Doc(key=f"weekly:row{i}", kind="weekly", text=flatten(r), ref="weekly_snapshots", title="snapshot")
        return
    by_week: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_week.setdefault(str(r["week"]), []).append(r)
    for week, items in sorted(by_week.items()):
        lines = [flatten({k: v for k, v in r.items() if k != "week"}).replace("\n", "; ") for r in items]
        when = next((_as_date(r.get(c)) for r in items for c in ("week_start", "saved_at", "captured_at", "created_at")
                     if _as_date(r.get(c))), None)
        yield Doc(key=f"weekly:{week}", kind="weekly", text=f"Week {week}\n" + "\n".join(lines),
                  ref=f"weekly_snapshots:{week}", title=f"week {week}", date=when, facets={"week": week})


def _docs_loader(kind: str) -> Callable[..., Iterator[Doc]]:
    def load(home: Home, size: int = 2000, overlap: int = 200, **_: Any) -> Iterator[Doc]:
        yield from _markdown_docs(kind, home.root.joinpath(*DOC_DIRS[kind]), home.root, size, overlap)
    return load


def load_one_on_one(home: Home, size: int = 2000, overlap: int = 200, **_: Any) -> Iterator[Doc]:
    yield from _markdown_docs("one-on-one", home.root.joinpath(*ONE_ON_ONE_DIR), home.root, size, overlap,
                              private=True, patterns=("*.md", "*.txt"))


LOADERS: dict[str, Callable[..., Iterable[Doc]]] = {
    "note": load_notes,
    "delegation": load_delegations,
    "belief": load_beliefs,
    "weekly": load_weekly,
    "brief": _docs_loader("brief"),
    "report": _docs_loader("report"),
    "one-on-one": load_one_on_one,
}
STORE_KINDS = {"delegation", "belief", "weekly"}
