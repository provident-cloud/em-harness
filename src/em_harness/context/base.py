"""What every `emh context <skill>` build shares.

A context is a compact JSON document a skill narrates from. It is computed here,
deterministically, from the store, config, notes and beliefs, as of one instant.
Every section either carries its data or says why it is missing:

    {"available": false, "reason": "no configured source fills pages"}

A section is unavailable when no configured collector fills a table it needs,
when that collector has never run, or when its latest run failed. A partial
run keeps the section but lists the failed units under `partial`, because the
rows of those units are missing, not empty.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import Any, Callable, Iterable

import duckdb

from .. import dates
from ..cliutil import json_default
from ..collectors import registry
from ..config import Config
from ..home import Home
from ..identity import Identity

CONTEXT_VERSION = 1


@dataclass
class Ctx:
    conn: duckdb.DuckDBPyConnection
    cfg: Config
    home: Home
    as_of: datetime
    unavailable: list[dict[str, str]] = field(default_factory=list)

    @property
    def h(self):
        return self.cfg.harness

    @property
    def tz(self) -> str:
        return self.h.cadence.timezone

    @cached_property
    def today(self) -> date:
        return dates.local_date(self.as_of, self.tz)

    @cached_property
    def identity(self) -> Identity:
        return Identity(self.h)

    @cached_property
    def caps(self) -> dict[str, list[str]]:
        return registry.capabilities(self.cfg)

    @cached_property
    def runs(self) -> dict[str, dict[str, Any]]:
        rows = self.rows(
            "SELECT r.source, r.status, r.rows, r.error, r.finished_at FROM ingest_runs r "
            "WHERE r.unit = '*' AND r.finished_at <= ? AND r.finished_at = (SELECT max(finished_at) FROM ingest_runs "
            "WHERE source = r.source AND unit = '*' AND finished_at <= ?)", self.as_of, self.as_of)
        out = {}
        for r in rows:
            failed = self.rows(
                "SELECT unit FROM ingest_runs WHERE source = ? AND finished_at = ? AND unit <> '*' "
                "AND status = 'error' ORDER BY unit", r["source"], r["finished_at"])
            r["failed_units"] = [f["unit"] for f in failed]
            r["age_minutes"] = int((self.as_of - r["finished_at"]).total_seconds() // 60)
            out[r["source"]] = r
        return out

    @cached_property
    def members(self) -> list[str]:
        """Active team members, config order, excluding the manager."""
        return [m.id for m in self.h.team.active_members()]

    @cached_property
    def team(self) -> set[str]:
        return {*self.members, self.h.manager.id}

    def label(self, role: str) -> str | None:
        return self.h.labels.get(role)

    def rows(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        cur = self.conn.execute(sql, list(params))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def days_ago(self, n: float) -> datetime:
        return self.as_of - timedelta(days=n)

    # ---------------------------------------------------------------- availability

    def table_state(self, table: str) -> tuple[bool, str | None, list[str]]:
        """(available, reason when not, failed units when partial)."""
        names = self.caps.get(table, [])
        if not names:
            return False, f"no configured source fills {table}", []
        partial: list[str] = []
        usable = False
        reasons = []
        for name in names:
            run = self.runs.get(name)
            if run is None:
                reasons.append(f"{name} has never been collected")
            elif run["status"] == "error":
                reasons.append(f"the latest {name} run failed: {run['error'] or 'see emh doctor'}")
            else:
                usable = True
                partial += [f"{name}:{u}" for u in run["failed_units"]]
        return usable, None if usable else "; ".join(reasons), partial

    def section(self, name: str, tables: Iterable[str], build: Callable[[], dict[str, Any] | list | None]) -> dict[str, Any]:
        partial: list[str] = []
        for t in tables:
            ok, reason, failed = self.table_state(t)
            if not ok:
                self.unavailable.append({"section": name, "reason": reason})
                return {"available": False, "reason": reason}
            partial += failed
        body = build()
        out: dict[str, Any] = {"available": True}
        if partial:
            out["partial"] = sorted(set(partial))
        if isinstance(body, dict):
            out.update(body)
        else:
            out["items"] = body
        return out

    def freshness(self) -> list[dict[str, Any]]:
        out = []
        for cls, _ in registry.enabled(self.cfg):
            run = self.runs.get(cls.name)
            if run is None:
                out.append({"source": cls.name, "status": "never", "age_minutes": None})
            else:
                out.append({"source": cls.name, "status": run["status"], "age_minutes": run["age_minutes"],
                            "stale": run["age_minutes"] > cls.max_age_minutes,
                            **({"failed_units": run["failed_units"]} if run["failed_units"] else {})})
        return sorted(out, key=lambda r: r["source"])


def principles(ctx: Ctx, skill: str) -> list[dict[str, Any]]:
    """The configured team principles that apply to `skill`, config order."""
    return [{"id": p.id, "title": p.title, "rule": p.rule, **({"why": p.why} if p.why else {})}
            for p in ctx.h.principles if p.applies(skill)]


def envelope(ctx: Ctx, skill: str, sections: dict[str, Any], **extra: Any) -> dict[str, Any]:
    rules = principles(ctx, skill)
    return {
        "skill": skill,
        "version": CONTEXT_VERSION,
        "as_of": ctx.as_of,
        "today": ctx.today,
        **extra,
        **({"principles": rules} if rules else {}),
        "freshness": ctx.freshness(),
        "unavailable": ctx.unavailable,
        **sections,
    }


def plain(value: Any) -> Any:
    """JSON-safe copy: dates and datetimes as ISO strings, tuples as lists."""
    return json.loads(json.dumps(value, default=json_default))


def short(text: str | None, n: int = 80) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"
