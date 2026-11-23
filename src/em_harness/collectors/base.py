"""The contract every collector implements, and the run loop that enforces it.

A collector declares which canonical tables it writes and how (snapshot or append),
splits its work into units (repositories, channels, services; a single "*" unit by
default) and implements `fetch(unit, since, cursor)`. `run()` does the rest in
three phases, and the order matters:

1. Prepare: open the store briefly to migrate the schema and read cursors, then close.
2. Fetch: call the tool for every unit with no store connection held. This is the
   slow part (network calls), and DuckDB has a single writer, so holding the lock
   here would block every other collector and reader for the whole fetch.
3. Write: one short transaction that replaces or appends rows, advances cursors for
   the units that succeeded, and records the run.

A unit that fails does not sink the others. The run is `ok` when every unit
loaded, `partial` when some did, and `error` when none did or the write failed.

Snapshot tables are protected against silent truncation: replacing rows that exist
with zero rows is refused (the old snapshot is kept and the run is an error)
unless the caller forces it, or the collector declares that table may legitimately
be empty and every unit succeeded.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, ClassVar, Literal

from .. import secrets as secretsmod
from ..config import Config, secret_refs
from ..home import Home
from ..identity import Identity
from ..storage import db
from .http import HttpClient

Mode = Literal["snapshot", "append"]


class EmptySnapshot(RuntimeError):
    """Refused to replace existing rows with nothing."""


@dataclass
class Fetched:
    """What one unit produced: rows per table, and the unit's new cursor if any."""
    rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    cursor: str | None = None


@dataclass
class UnitResult:
    unit: str
    status: Literal["ok", "error"]
    rows: int = 0
    error: str | None = None


@dataclass
class RunResult:
    source: str
    status: Literal["ok", "partial", "error"]
    rows: int
    units: list[UnitResult]
    started_at: datetime
    finished_at: datetime
    error: str | None = None
    dry_run: bool = False
    table_rows: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        failed = [u for u in self.units if u.status == "error"]
        parts = [f"[{self.source}] {self.status}: {self.rows} rows"]
        if self.dry_run:
            parts.append("(dry run, nothing written)")
        if failed:
            parts.append(f"{len(failed)}/{len(self.units)} units failed")
            parts.append("; ".join(f"{u.unit}: {u.error}" for u in failed[:5]))
        if self.error:
            parts.append(self.error)
        return " ".join(parts)


@dataclass
class CollectorContext:
    home: Home
    config: Config
    identity: Identity
    secret: Callable[..., str] = secretsmod.resolve
    # Test seams: replace the network, the clock and sleeping.
    transport: Callable | None = None
    clock: Callable[[], datetime] = db.utcnow
    sleep: Callable[[float], None] = time.sleep


def _cell(value: Any) -> Any:
    """Mappings (e.g. metric dimensions) are stored as canonical JSON text."""
    return json.dumps(value, sort_keys=True) if isinstance(value, dict) else value


def _msg(exc: BaseException, limit: int = 300) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:limit]


class Collector:
    name: ClassVar[str] = ""        # appears in ingest_runs.source and in rows' `source`
    section: ClassVar[str] = ""     # the sources.<section> it reads settings from
    kind: ClassVar[str] = ""        # the sources.<section>.kind it serves
    tables: ClassVar[dict[str, Mode]] = {}
    # Snapshot tables whose rows carry the unit in a column. When a run is partial,
    # only the succeeded units' rows are replaced, so a failed unit keeps its
    # previous rows instead of vanishing. A name ending in "[]" is a list column
    # (a row may belong to several units). A table that no successful unit reported
    # at all (its key absent from every ok Fetched.rows) is left untouched on a
    # partial run, so collectors whose units feed different tables need no column.
    unit_column: ClassVar[dict[str, str]] = {}
    # Snapshot tables that may legitimately become empty (e.g. no open pages).
    empty_ok: ClassVar[frozenset[str]] = frozenset()
    # Doctor warns when the newest ok run is older than this.
    max_age_minutes: ClassVar[int] = 24 * 60

    def __init__(self, ctx: CollectorContext, settings: Any):
        self.ctx = ctx
        self.settings = settings

    # ---- subclasses implement

    def units(self) -> list[str]:
        return [db.ALL_UNITS]

    def fetch(self, unit: str, since: datetime | None, cursor: str | None) -> Fetched:
        raise NotImplementedError

    # ---- helpers for subclasses

    def credential_refs(self) -> list[tuple[str, str]]:
        return secret_refs(self.settings, f"sources.{self.section}")

    def secret(self, attr: str) -> str:
        """Resolve one of this source's credential fields by attribute name."""
        ref = getattr(self.settings, attr)
        if ref is None:
            raise secretsmod.SecretError(f"sources.{self.section}.{attr} is not configured")
        return self.ctx.secret(ref, label=f"sources.{self.section}.{attr}")

    def member(self, *raws: str | None) -> str | None:
        """Roster id for the first of `raws` that resolves (e.g. an email, then a name)."""
        for raw in raws:
            hit = self.ctx.identity.resolve(raw, self.kind)
            if hit:
                return hit
        return None

    def now(self) -> datetime:
        return self.ctx.clock()

    def http(self, base_url: str = "", **opts: Any) -> HttpClient:
        """An HttpClient wired to the context's transport and sleep (fakes in tests)."""
        opts.setdefault("transport", self.ctx.transport)
        opts.setdefault("sleep", self.ctx.sleep)
        return HttpClient(base_url, **opts)

    def read_previous(self, conn) -> None:
        """Optional. Called during prepare with an open connection, before any fetch, so
        a collector can compare against what it stored last time (e.g. to detect a
        project's target date moving). Must only read."""

    # ---- framework

    def run(self, *, since: datetime | None = None, dry_run: bool = False, force: bool = False) -> RunResult:
        started = db.utcnow()
        run_id = uuid.uuid4().hex[:12]
        try:
            units = list(self.units())
        except Exception as e:
            return self._finish_error(run_id, started, [], f"could not list units: {_msg(e)}", dry_run)
        if not units:
            return self._finish_error(run_id, started, [], "no units to collect (check the source config)", dry_run)

        cursors = self._prepare(units, dry_run)

        # Phase 2: fetch with no connection held.
        batches: dict[str, list[dict[str, Any]]] = {t: [] for t in self.tables}
        reported: set[str] = set()  # tables some successful unit spoke for, even with 0 rows
        results: list[UnitResult] = []
        new_cursors: dict[str, str] = {}
        for unit in units:
            try:
                got = self.fetch(unit, since, None if since else cursors.get(unit))
                stray = set(got.rows) - set(self.tables)
                if stray:
                    raise ValueError(f"fetch returned undeclared table(s): {', '.join(sorted(stray))}")
                n = 0
                for table, rows in got.rows.items():
                    batches[table].extend(rows)
                    reported.add(table)
                    n += len(rows)
                results.append(UnitResult(unit, "ok", n))
                if got.cursor is not None:
                    new_cursors[unit] = got.cursor
            except Exception as e:
                results.append(UnitResult(unit, "error", 0, _msg(e)))

        ok_units = [r.unit for r in results if r.status == "ok"]
        status: Literal["ok", "partial", "error"]
        status = "ok" if len(ok_units) == len(units) else ("partial" if ok_units else "error")
        table_rows = {t: len(rows) for t, rows in batches.items()}
        total = sum(table_rows.values())

        if dry_run:
            return RunResult(self.name, status, total, results, started, db.utcnow(),
                             error="every unit failed" if status == "error" else None,
                             dry_run=True, table_rows=table_rows)
        if status == "error":
            return self._finish_error(run_id, started, results, "every unit failed; nothing written", False)

        # Phase 3: one short write transaction.
        try:
            conn = db.connect(self.ctx.home.db_path)
        except Exception as e:
            return RunResult(self.name, "error", 0, results, started, db.utcnow(), error=_msg(e))
        try:
            conn.execute("BEGIN")
            had_errors = len(ok_units) < len(units)
            for table, mode in self.tables.items():
                rows = batches[table]
                if had_errors and table not in reported:
                    continue  # only failed units feed this table: keep its previous rows
                if mode == "snapshot":
                    self._replace(conn, table, rows, ok_units, had_errors, force)
                elif mode == "append":
                    self._insert(conn, table, rows)
                else:
                    raise ValueError(f"unknown mode {mode!r} for table {table}")
            for unit, value in new_cursors.items():
                db.set_cursor(conn, self.name, unit, value)
            finished = db.utcnow()
            self._record(conn, run_id, started, finished, results, status, total, None)
            conn.execute("COMMIT")
            return RunResult(self.name, status, total, results, started, finished, table_rows=table_rows)
        except Exception as e:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            finished = db.utcnow()
            err = _msg(e)
            try:
                self._record(conn, run_id, started, finished, results, "error", 0, err)
            except Exception:
                pass  # recording must never mask the real failure
            return RunResult(self.name, "error", 0, results, started, finished, error=err)
        finally:
            conn.close()

    def _prepare(self, units: list[str], dry_run: bool) -> dict[str, str | None]:
        """Phase 1. Dry runs never write, so they read cursors only from an existing store."""
        path = self.ctx.home.db_path
        if dry_run:
            if not path.exists():
                return {}
            conn = db.connect(path, read_only=True)
            try:
                if db.schema_version(conn) is None:
                    return {}
                self.read_previous(conn)
                return {u: db.get_cursor(conn, self.name, u) for u in units}
            finally:
                conn.close()
        conn = db.connect(path)
        try:
            db.migrate(conn)
            self.read_previous(conn)
            return {u: db.get_cursor(conn, self.name, u) for u in units}
        finally:
            conn.close()

    def _finish_error(self, run_id: str, started: datetime, results: list[UnitResult],
                      error: str, dry_run: bool) -> RunResult:
        finished = db.utcnow()
        if not dry_run:
            try:
                conn = db.connect(self.ctx.home.db_path)
                try:
                    db.migrate(conn)
                    self._record(conn, run_id, started, finished, results, "error", 0, error)
                finally:
                    conn.close()
            except Exception:
                pass
        return RunResult(self.name, "error", 0, results, started, finished, error=error, dry_run=dry_run)

    def _record(self, conn, run_id: str, started: datetime, finished: datetime,
                results: list[UnitResult], status: str, total: int, error: str | None) -> None:
        if not (len(results) == 1 and results[0].unit == db.ALL_UNITS):
            for r in results:
                db.record_run(conn, run_id=run_id, source=self.name, unit=r.unit, status=r.status,
                              started_at=started, finished_at=finished, rows=r.rows, error=r.error)
        if error is None:
            failed = [f"{r.unit}: {r.error}" for r in results if r.status == "error"]
            error = "; ".join(failed)[:500] or None
        db.record_run(conn, run_id=run_id, source=self.name, unit=db.ALL_UNITS, status=status,
                      started_at=started, finished_at=finished, rows=total, error=error)

    def _replace(self, conn, table: str, rows: list[dict[str, Any]], ok_units: list[str],
                 had_errors: bool, force: bool) -> None:
        where, params = "source = ?", [self.name]
        col = self.unit_column.get(table)
        if had_errors and col:
            if col.endswith("[]"):  # a list column: rows tagged with any succeeded unit
                where += f" AND list_has_any({col[:-2]}, ?::VARCHAR[])"
                params.append(list(ok_units))
            else:
                where += f" AND {col} IN ({', '.join('?' for _ in ok_units)})"
                params += ok_units
        existing = conn.execute(f"SELECT count(*) FROM {table} WHERE {where}", params).fetchone()[0]
        if not rows and existing and not force:
            if had_errors or table not in self.empty_ok:
                raise EmptySnapshot(
                    f"refusing to replace {existing} {table} row(s) with 0; previous snapshot kept "
                    f"(re-run with --force if the source is really empty)"
                )
        conn.execute(f"DELETE FROM {table} WHERE {where}", params)
        self._insert(conn, table, rows)

    def _insert(self, conn, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        cols = db.table_columns(conn, table)
        known = set(cols)
        now = db.utcnow()
        values = []
        for r in rows:
            stray = set(r) - known
            if stray:
                raise ValueError(f"{table} has no column(s) {', '.join(sorted(stray))}")
            row = {**r, "source": self.name} if "source" in known else dict(r)
            if "ingested_at" in known:
                row.setdefault("ingested_at", now)
            values.append([_cell(row.get(c)) for c in cols])
        placeholders = ", ".join("?" for _ in cols)
        conn.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})", values)
