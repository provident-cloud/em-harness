"""Paging collector for PagerDuty (REST API v2).

Two units:

- `pages`  -> pages: every incident on the configured services created inside the
              window (`window_days`, or `--since`), whatever its status, replaced
              each run because status moves from triggered to resolved. Each one's
              log entries give who was paged first, who acknowledged and how fast,
              whether and to whom it escalated, and who resolved it. A configured
              noise rule (a case-insensitive regex on the title) sets noise_reason.
- `shifts` -> oncall_shifts: on-call entries for the configured schedules (or
              escalation policy) from the start of the window to two weeks ahead.

The tool calls them incidents; this project calls them pages: automated alerts that
notified the on-call engineer.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from ..storage.db import parse_ts
from .base import Collector, Fetched
from .http import HttpClient, paginate
from .registry import register

API = "https://api.pagerduty.com"
PAGE_LIMIT = 100
MAX_OFFSET = 10_000      # the API refuses offsets past this
LOOKAHEAD_DAYS = 14
MAX_ONCALL_RANGE_DAYS = 90


def _who(ref: dict | None) -> str | None:
    return ((ref or {}).get("summary") or "").strip() or None


def _assignees(entry: dict) -> list[str]:
    people = entry.get("assignees") or entry.get("assigned_users") or []
    return [n for n in (_who(p) for p in people) if n]


def escalation(entries: list[dict], created_at) -> dict[str, Any]:
    """First assignee, acknowledgement, escalations and resolver from a log timeline."""
    out: dict[str, Any] = {"first_assignee": None, "acked_at": None, "ack_by": None, "ack_latency_sec": None,
                           "escalated": False, "escalation_count": 0, "escalated_to": [],
                           "resolved_by": None, "resolved_at": None}
    for e in sorted(entries, key=lambda e: e.get("created_at") or ""):
        kind = e.get("type") or ""
        if kind in ("assign_log_entry", "notify_log_entry") and out["first_assignee"] is None:
            names = _assignees(e) or [n for n in (_who(e.get("user")),) if n]
            out["first_assignee"] = names[0] if names else None
        elif kind == "acknowledge_log_entry" and out["acked_at"] is None:
            out["acked_at"] = parse_ts(e.get("created_at"))
            out["ack_by"] = _who(e.get("agent"))
            if created_at and out["acked_at"]:
                delta = int((out["acked_at"] - created_at).total_seconds())
                out["ack_latency_sec"] = delta if delta >= 0 else None
        elif kind == "escalate_log_entry":
            out["escalated"] = True
            out["escalation_count"] += 1
            for name in _assignees(e):
                if name not in out["escalated_to"]:
                    out["escalated_to"].append(name)
        elif kind == "resolve_log_entry" and out["resolved_by"] is None:
            out["resolved_by"] = _who(e.get("agent"))
            out["resolved_at"] = parse_ts(e.get("created_at"))
    return out


class PagerDutyCollector(Collector):
    name = "pagerduty"
    section = "paging"
    kind = "pagerduty"
    tables = {"pages": "snapshot", "oncall_shifts": "snapshot"}
    empty_ok = frozenset({"pages"})
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        units = []
        if self.settings.service_ids:
            units.append("pages")
        if self.settings.schedule_ids or self.settings.escalation_policy_id:
            units.append("shifts")
        return units

    def _client(self) -> HttpClient:
        if not hasattr(self, "_pd"):
            token = self.secret("credential")
            self._pd = self.http(API, headers={"Authorization": f"Token token={token}",
                                               "Accept": "application/vnd.pagerduty+json;version=2"})
        return self._pd

    def _offset_list(self, path: str, params: list[tuple[str, Any]], key: str, what: str) -> list[dict]:
        def page(offset):
            offset = offset or 0
            if offset >= MAX_OFFSET:
                raise RuntimeError(f"{what}: more than {MAX_OFFSET} results; shorten the window")
            data = self._client().get(path, params=params + [("limit", PAGE_LIMIT), ("offset", offset)]) or {}
            items = data.get(key) or []
            return items, (offset + len(items)) if data.get("more") and items else None
        return paginate(page, what=what)

    def fetch(self, unit, since, cursor) -> Fetched:
        start = since or self.now() - timedelta(days=self.settings.window_days)
        return self._pages(start) if unit == "pages" else self._shifts(start)

    # ---------------------------------------------------------------- pages

    def _pages(self, start) -> Fetched:
        params = [("since", start.isoformat()), ("until", self.now().isoformat()), ("time_zone", "UTC"),
                  ("statuses[]", "triggered"), ("statuses[]", "acknowledged"), ("statuses[]", "resolved")]
        params += [("service_ids[]", s) for s in self.settings.service_ids]
        incidents = self._offset_list("/incidents", params, "incidents", "incidents")
        rules = [(re.compile(r.match, re.IGNORECASE), r.reason) for r in self.settings.noise_rules]
        rows = []
        for inc in incidents:
            entries = self._offset_list(f"/incidents/{inc['id']}/log_entries", [("is_overview", "false")],
                                        "log_entries", f"log entries of incident {inc.get('incident_number')}")
            rows.append(self._page(inc, entries, rules))
        return Fetched({"pages": rows})

    def _page(self, inc: dict, entries: list[dict], rules) -> dict[str, Any]:
        created = parse_ts(inc.get("created_at"))
        esc = escalation(entries, created)
        assignments = inc.get("assignments") or []
        assignee = _who((assignments[0] or {}).get("assignee")) if assignments else None
        title = inc.get("title") or ""
        noise = next((reason for pattern, reason in rules if pattern.search(title)), None)
        resolved_at = parse_ts(inc.get("resolved_at")) or (esc["resolved_at"] if inc.get("status") == "resolved"
                                                           else None)
        return {
            "source_id": inc.get("id"),
            "number": inc.get("incident_number"),
            "title": title,
            "status": inc.get("status"),
            "urgency": inc.get("urgency"),
            "service": _who(inc.get("service")),
            "dedup_key": inc.get("incident_key"),
            "assignee_raw": assignee,
            "assignee_id": self.member(assignee),
            "first_assignee": esc["first_assignee"],
            "acked_at": esc["acked_at"],
            "ack_by": esc["ack_by"],
            "ack_latency_sec": esc["ack_latency_sec"],
            "escalated": esc["escalated"],
            "escalation_count": esc["escalation_count"],
            "escalated_to": esc["escalated_to"],
            "resolved_by": esc["resolved_by"],
            "noise_reason": noise,
            "created_at": created,
            "resolved_at": resolved_at,
        }

    # ---------------------------------------------------------------- shifts

    def _shifts(self, start) -> Fetched:
        until = self.now() + timedelta(days=LOOKAHEAD_DAYS)
        start = max(start, until - timedelta(days=MAX_ONCALL_RANGE_DAYS))
        params: list[tuple[str, Any]] = [("since", start.isoformat()), ("until", until.isoformat()),
                                         ("time_zone", "UTC")]
        params += [("schedule_ids[]", s) for s in self.settings.schedule_ids]
        if self.settings.escalation_policy_id:
            params.append(("escalation_policy_ids[]", self.settings.escalation_policy_id))
        rows, seen = [], set()
        for oc in self._offset_list("/oncalls", params, "oncalls", "on-call entries"):
            who = _who(oc.get("user"))
            row = {
                "schedule_id": (oc.get("schedule") or {}).get("id"),
                "level": oc.get("escalation_level"),
                "member_raw": who,
                "member_id": self.member(who),
                "starts_at": parse_ts(oc.get("start")),
                "ends_at": parse_ts(oc.get("end")),
            }
            key = (row["schedule_id"], row["level"], who, row["starts_at"], row["ends_at"])
            if key not in seen:
                seen.add(key)
                rows.append(row)
        return Fetched({"oncall_shifts": rows})


register(PagerDutyCollector)
