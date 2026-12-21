"""Observability collector for Datadog (REST API).

Units, each present only when configured:

- `monitors`     -> monitors (snapshot): monitors matching `monitors.query` (monitor
                    search syntax, e.g. "team:platform"), with status, tags,
                    priority, mute expiry and last trigger. A muted monitor can be
                    alerting while notifying nobody, so the mute is kept.
- `slos`         -> slos (append): SLOs matching `slos.query` (a tags query), one
                    observation per SLO and timeframe per run, with the measured
                    SLI and the error budget left. The trend accrues from repeated
                    runs. `slos.scope_tag` names the tag copied into `scope`.
- `metric:<key>` -> metric_points (append): each `metrics[]` query. `group_by` tags
                    become the point's dimensions. Each metric keeps its own cursor,
                    so a run fetches only points newer than the last one stored (at
                    most a day back); a bucket that is still filling is left for the
                    next run. `--since` ignores the cursor and can store a point twice.

Real-user monitoring is not collected yet.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..storage.db import parse_ts
from .base import Collector, Fetched
from .http import HttpClient, paginate
from .registry import register

MAX_BACKFILL = timedelta(hours=24)
FIRST_RUN = timedelta(hours=24)
DEFAULT_TIMEFRAME_S = 7 * 86400
STATUS = {"ok": "ok", "alert": "alert", "warn": "warn", "no data": "no_data", "skipped": "skipped",
          "ignored": "ignored", "unknown": "unknown"}


def api_base(site: str) -> str:
    return f"https://api.{site.strip().rstrip('/')}"


# Stored for a time past anything a date can hold: Datadog marks a monitor muted with
# no end ("muted forever") with the largest 64-bit integer. Readers compare
# `muted_until > now`, so the far future keeps it muted.
INDEFINITE = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc)


def epoch(value: Any) -> datetime | None:
    """Datadog epoch seconds -> aware UTC; 0 and None mean "not set"."""
    if not value:
        return None
    if value >= INDEFINITE.timestamp():
        return INDEFINITE
    return datetime.fromtimestamp(value, timezone.utc)


def budget_remaining_pct(sli: float | None, target: float | None) -> float | None:
    """Share of the error budget left, in percent. Negative when overspent; None when
    the target leaves no budget (100%) or an input is missing.

    budget = 100 - target (the failure share the target allows)
    spent  = 100 - sli    (the failure share actually observed)
    """
    if sli is None or target is None:
        return None
    budget = 100.0 - float(target)
    if budget <= 0:
        return None
    return (1.0 - (100.0 - float(sli)) / budget) * 100.0


def timeframe_seconds(tf: str | None) -> int:
    """'7d' / '12h' / '30m' -> seconds; anything else falls back to seven days."""
    if not tf or len(tf) < 2:
        return DEFAULT_TIMEFRAME_S
    mult = {"d": 86400, "h": 3600, "m": 60}.get(tf[-1])
    try:
        return int(tf[:-1]) * mult if mult else DEFAULT_TIMEFRAME_S
    except ValueError:
        return DEFAULT_TIMEFRAME_S


def with_group_by(query: str, group_by: list[str]) -> str:
    """Add a `by {…}` clause after the first scope, unless the query has one."""
    if not group_by or " by {" in query:
        return query
    close = query.find("}")
    clause = " by {" + ",".join(group_by) + "}"
    return query + clause if close < 0 else query[:close + 1] + clause + query[close + 1:]


def series_dims(series: dict, group_by: list[str]) -> dict[str, str]:
    tags = series.get("tag_set") or [t for t in (series.get("scope") or "").split(",") if ":" in t]
    pairs = dict(t.strip().split(":", 1) for t in tags if ":" in t)
    return {k: pairs[k] for k in group_by if k in pairs}


class DatadogCollector(Collector):
    name = "datadog"
    section = "observability"
    kind = "datadog"
    tables = {"monitors": "snapshot", "slos": "append", "metric_points": "append"}
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        out = []
        if self.settings.monitors:
            out.append("monitors")
        if self.settings.slos:
            out.append("slos")
        out += [f"metric:{m.key}" for m in self.settings.metrics]
        return out

    def _client(self) -> HttpClient:
        if not hasattr(self, "_dd"):
            self._dd = self.http(api_base(self.settings.site), headers={
                "DD-API-KEY": self.secret("api_key"), "DD-APPLICATION-KEY": self.secret("app_key")})
        return self._dd

    def fetch(self, unit, since, cursor) -> Fetched:
        if unit == "monitors":
            return self._monitors()
        if unit == "slos":
            return self._slos()
        key = unit.split(":", 1)[1]
        spec = next(m for m in self.settings.metrics if m.key == key)
        return self._metric(spec, since, cursor)

    # ---------------------------------------------------------------- monitors

    def _monitors(self) -> Fetched:
        def page(n):
            n = n or 0
            data = self._client().get("/api/v1/monitor/search",
                                      params={"query": self.settings.monitors.query, "page": n, "per_page": 100}) or {}
            items = data.get("monitors") or []
            count = (data.get("metadata") or {}).get("page_count", 1)
            return items, n + 1 if items and n + 1 < count else None
        rows = [{
            "source_id": str(m.get("id")),
            "name": m.get("name"),
            "status": STATUS.get((m.get("status") or "").strip().lower(), (m.get("status") or "").lower() or None),
            "type": m.get("type"),
            "tags": list(m.get("tags") or []),
            "priority": m.get("priority"),
            "muted_until": epoch(m.get("muted_until_ts")),
            "last_triggered": epoch(m.get("last_triggered_ts")),
        } for m in paginate(page, what="monitors")]
        return Fetched({"monitors": rows})

    # ---------------------------------------------------------------- SLOs

    def _slos(self) -> Fetched:
        dd = self._client()

        def page(offset):
            offset = offset or 0
            data = dd.get("/api/v1/slo", params={"tags_query": self.settings.slos.query,
                                                 "limit": 100, "offset": offset}) or {}
            items = data.get("data") or []
            return items, offset + len(items) if len(items) == 100 else None

        now = self.now()
        to_ts = int(now.timestamp())
        rows = []
        for slo in paginate(page, what="SLOs"):
            for thr in slo.get("thresholds") or []:
                tf = thr.get("timeframe")
                hist = dd.get(f"/api/v1/slo/{slo['id']}/history",
                              params={"from_ts": to_ts - timeframe_seconds(tf), "to_ts": to_ts}) or {}
                sli = ((hist.get("data") or {}).get("overall") or {}).get("sli_value")
                target = thr.get("target")
                rows.append({
                    "source_id": f"{slo['id']}:{tf}",
                    "ts": now,
                    "name": slo.get("name"),
                    "scope": self._scope(slo.get("tags")),
                    "timeframe": tf,
                    "target_pct": target,
                    "sli_value": sli,
                    "budget_remaining_pct": budget_remaining_pct(sli, target),
                })
        return Fetched({"slos": rows})

    def _scope(self, tags: list[str] | None) -> str | None:
        key = self.settings.slos.scope_tag if self.settings.slos else None
        if not key:
            return None
        prefix = key + ":"
        return next((t[len(prefix):] for t in tags or [] if t.startswith(prefix)), None)

    # ---------------------------------------------------------------- metrics

    def _metric(self, spec, since, cursor) -> Fetched:
        now = self.now()
        last = parse_ts(cursor) if cursor else None
        if since:
            start = since
        elif last:
            start = max(last, now - MAX_BACKFILL)
        else:
            start = now - FIRST_RUN
        data = self._client().get("/api/v1/query", params={
            "from": int(start.timestamp()), "to": int(now.timestamp()),
            "query": with_group_by(spec.query, spec.group_by)}) or {}
        if data.get("status") == "error":
            raise RuntimeError(f"metric query {spec.key!r}: {data.get('error') or 'error'}")
        last_ms = int(last.timestamp() * 1000) if (last and not since) else 0
        now_ms = int(now.timestamp() * 1000)
        rows, newest = [], last_ms
        for s in data.get("series") or []:
            dims = series_dims(s, spec.group_by)
            interval_ms = int(s.get("interval") or 0) * 1000
            for ts_ms, value in s.get("pointlist") or []:
                if value is None or ts_ms <= last_ms or ts_ms + interval_ms > now_ms:
                    continue
                rows.append({"key": spec.key, "ts": datetime.fromtimestamp(ts_ms / 1000, timezone.utc),
                             "dims_json": dims, "value": float(value), "unit": spec.unit})
                newest = max(newest, int(ts_ms))
        cursor_out = datetime.fromtimestamp(newest / 1000, timezone.utc).isoformat() if rows else None
        return Fetched({"metric_points": rows}, cursor=cursor_out)


register(DatadogCollector)
