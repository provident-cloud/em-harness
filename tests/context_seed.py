"""A synthetic, fully fictional store for context and snapshot tests.

Everything is relative to AS_OF, a Wednesday afternoon in ISO week 2026-W11
(team time zone America/Chicago from the example config). The roster is the
example one: manager dana; members alice, bob, carol, erin; former member frank.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from em_harness import beliefs, cli, home as homemod
from em_harness.config import load
from em_harness.context.base import Ctx
from em_harness.notes import delegations as dl
from em_harness.notes import intake
from em_harness.notes import one_on_one as ooo
from em_harness.storage import db

AS_OF = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)
WEEK = "2026-W11"
PREV = "2026-W10"
TZ = "America/Chicago"


def at(day: int, hour: int = 15, month: int = 3) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=timezone.utc)


def _insert(conn, table, rows):
    for row in rows:
        row = {"source": "seed", "ingested_at": AS_OF - timedelta(hours=1), **row}
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                     list(row.values()))


def _wi(key, title, state_type, category, state, assignee=None, **kw):
    return {"source": "linear", "source_id": key.lower(), "key": key, "team_key": "ENG", "title": title,
            "state": state, "state_type": state_type, "state_category": category, "priority": kw.pop("priority", 3),
            "assignee_id": assignee, "assignee_raw": assignee, "labels": kw.pop("labels", []),
            "created_at": kw.pop("created_at", at(1)), "updated_at": kw.pop("updated_at", at(10)),
            "url": f"https://tracker.example.com/{key}", **kw}


WORK_ITEMS = [
    _wi("ENG-101", "feat: export reports to CSV", "completed", "done", "Done", "alice", labels=["Feature"],
        estimate=3, started_at=at(5), completed_at=at(10), created_at=at(20, month=2)),
    _wi("ENG-102", "Fix timeout on the report page", "completed", "done", "Done", "bob", labels=["Bug"],
        started_at=at(6), completed_at=at(9, 18)),
    _wi("ENG-103", "refactor: query builder", "completed", "done", "Done", "alice", started_at=at(2),
        completed_at=at(4), updated_at=at(4)),
    _wi("ENG-104", "Dashboard spacing tweaks", "completed", "done", "Done", "carol", labels=["frontend"],
        started_at=at(9), completed_at=at(10)),
    _wi("ENG-105", "Cache warmup for Globex reports", "started", "in_progress", "In Progress", "alice",
        labels=["committed", "M"], due_date=date(2026, 3, 27), started_at=at(6)),
    _wi("ENG-106", "Rate limiting for the Initech API", "unstarted", "todo", "Todo", None,
        labels=["committed", "L"], due_date=date(2026, 4, 10), priority=2),
    _wi("ENG-107", "Investigate flaky ingest job", "started", "in_progress", "In Progress", "bob",
        updated_at=at(25, month=2), started_at=at(20, month=2)),
    _wi("ENG-108", "Backfill job for old exports", "started", "in_progress", "In Progress", "bob", started_at=at(9)),
    _wi("ENG-109", "Retry policy for webhooks", "started", "in_progress", "In Progress", "bob", started_at=at(9)),
    _wi("ENG-110", "Ingest metrics dashboard", "started", "in_progress", "In Progress", "bob", started_at=at(10)),
    _wi("ENG-112", "Export fails for Hooli workspaces", "triage", "triage", "Triage", None, priority=2,
        created_at=at(10), updated_at=at(10)),
    _wi("ENG-113", "Something is off with numbers", "triage", "triage", "Triage", None, labels=["needs-info"],
        created_at=at(20, month=2), updated_at=at(22, month=2)),
    _wi("ENG-114", "Old idea nobody picked up", "backlog", "backlog", "Backlog", None,
        created_at=datetime(2025, 11, 1, tzinfo=timezone.utc), updated_at=datetime(2025, 12, 1, tzinfo=timezone.utc)),
    _wi("ENG-115", "Support single sign-on for Umbrella", "backlog", "backlog", "Backlog", None, priority=2,
        created_at=at(1), updated_at=at(5)),
    _wi("ENG-116", "test: end-to-end coverage for exports", "started", "in_review", "In Review", "erin",
        started_at=at(2), updated_at=at(5)),
    _wi("ENG-117", "Docs for the old importer", "completed", "done", "Done", None, started_at=at(9),
        completed_at=at(10), assignee_raw="frank@example.com"),
    _wi("ENG-118", "Webhook signing", "started", "in_progress", "Ready to Release", "carol", started_at=at(1),
        updated_at=at(2)),
]

PROJECTS = [
    {"source": "linear", "source_id": "p1", "name": "Query Engine Migration", "status": "In Progress",
     "status_type": "started", "health": "on_track", "health_updated_at": at(2), "rag": "amber",
     "rag_reason": "target in 10d at 60%", "lead_id": "alice", "lead_secondary_id": "bob",
     "group_name": "Query Engine Migration", "progress": 0.6, "target_date": date(2026, 3, 21),
     "first_target_date": date(2026, 3, 7), "target_date_moves": 2, "slip_days": 14, "issues_total": 10,
     "issues_done": 6, "issues_open": 2, "issues_wip": 2, "url": "https://tracker.example.com/p1"},
    {"source": "linear", "source_id": "p2", "name": "Public API v2", "status": "In Progress",
     "status_type": "started", "health": None, "rag": "red", "rag_reason": "5d past target at 40%",
     "lead_id": "carol", "group_name": "Public API v2", "progress": 0.4, "target_date": date(2026, 3, 6),
     "first_target_date": date(2026, 3, 6), "target_date_moves": 1, "slip_days": 0, "issues_total": 5,
     "issues_done": 2, "issues_open": 2, "issues_wip": 1, "url": "https://tracker.example.com/p2"},
    {"source": "linear", "source_id": "p3", "name": "Legacy Cleanup", "status": "Completed",
     "status_type": "completed", "rag": "done", "rag_reason": "status completed", "lead_id": "bob",
     "progress": 1.0, "target_date": date(2026, 2, 20), "first_target_date": date(2026, 2, 10),
     "target_date_moves": 2, "slip_days": 10, "accuracy_days": 10, "completed_at": at(20, month=2)},
    {"source": "linear", "source_id": "p4", "name": "Search Revamp", "status": "Completed",
     "status_type": "completed", "rag": "done", "rag_reason": "status completed", "lead_id": "alice",
     "progress": 1.0, "target_date": date(2026, 2, 5), "first_target_date": date(2026, 2, 5),
     "target_date_moves": 1, "slip_days": 0, "accuracy_days": -6, "completed_at": at(30, month=1)},
]

DATE_CHANGES = [
    {"source": "linear", "project_source_id": "p1", "changed_at": at(1, month=2), "from_date": None,
     "to_date": date(2026, 3, 7), "actor_id": "alice"},
    {"source": "linear", "project_source_id": "p1", "changed_at": at(10), "from_date": date(2026, 3, 7),
     "to_date": date(2026, 3, 21), "actor_id": "alice"},
]

CYCLES = [{"source": "linear", "source_id": "c12", "team_key": "ENG", "number": 12, "name": "Cycle 12",
           "starts_at": at(2), "ends_at": at(16), "progress": 0.45, "is_current": True,
           "scope_history": "[10, 11, 12]", "completed_scope_history": "[0, 3, 5]"}]

REVIEWS = [
    {"source": "github", "source_id": "api-41", "repo": "api", "number": 41, "title": "ENG-105 cache warmup",
     "author_id": "alice", "author_raw": "alice-a", "review_state": "review_required", "is_draft": False,
     "requested_reviewers": ["dana-example"], "requested_reviewer_ids": ["dana"], "reviewed_by": [],
     "reviewer_ids": [], "additions": 300, "deletions": 20, "created_at": at(9, 12), "updated_at": at(9, 12),
     "url": "https://git.example.com/acme/api/pull/41"},
    {"source": "github", "source_id": "web-7", "repo": "web", "number": 7, "title": "ENG-108 backfill draft",
     "author_id": "bob", "author_raw": "bobbrown", "review_state": "none", "is_draft": True,
     "requested_reviewers": [], "requested_reviewer_ids": [], "created_at": at(1, month=2),
     "updated_at": at(1, month=2), "url": "https://git.example.com/acme/web/pull/7"},
    {"source": "github", "source_id": "api-30", "repo": "api", "number": 30, "title": "Token refresh rework",
     "author_id": "carol", "author_raw": "carolc", "review_state": "changes_requested", "is_draft": False,
     "requested_reviewers": [], "requested_reviewer_ids": [], "reviewed_by": ["alice-a"], "reviewer_ids": ["alice"],
     "first_review_at": at(22, month=2), "created_at": at(20, month=2), "updated_at": at(24, month=2),
     "url": "https://git.example.com/acme/api/pull/30"},
    {"source": "github", "source_id": "api-45", "repo": "api", "number": 45, "title": "ENG-116 e2e export tests",
     "author_id": "erin", "author_raw": "erin-qa", "review_state": "approved", "is_draft": False,
     "requested_reviewers": [], "requested_reviewer_ids": [], "reviewed_by": ["alice-a"], "reviewer_ids": ["alice"],
     "first_review_at": at(4), "created_at": at(3), "updated_at": at(4),
     "url": "https://git.example.com/acme/api/pull/45"},
]


def _merged(repo, number, title, author, merged, adds=50, dels=10, reviewers=("bob",)):
    return {"source": "github", "source_id": f"{repo}-{number}", "repo": repo, "number": number, "title": title,
            "author_id": author, "author_raw": author, "additions": adds, "deletions": dels,
            "created_at": merged - timedelta(days=1), "merged_at": merged, "reviewer_ids": list(reviewers),
            "url": f"https://git.example.com/acme/{repo}/pull/{number}"}


MERGED = [
    _merged("api", 40, "feat: ENG-101 csv export", "alice", at(10, 14), adds=1200, dels=100),
    _merged("ingest", 12, "fix: ENG-102 report timeout", "bob", at(9, 16), adds=40),
    _merged("web", 5, "chore: bump dependencies", "alice", at(10, 16), adds=10),
    _merged("infra", 3, "perf: batch ingest writes", "alice", at(9, 17), adds=80),
    _merged("api", 38, "refactor: ENG-103 query builder", "alice", at(3)),
    _merged("api", 39, "Fix login redirect", "bob", at(4)),
]

PAGES = [
    {"source": "pagerduty", "source_id": "q501", "number": 501, "title": "API latency high", "status": "resolved",
     "urgency": "high", "service": "api", "assignee_id": "alice", "first_assignee": "alice", "escalated": True,
     "escalation_count": 1, "escalated_to": ["bob"], "created_at": at(10, 4), "resolved_at": at(10, 5),
     "ack_latency_sec": 600},
    {"source": "pagerduty", "source_id": "q502", "number": 502, "title": "synthetic check failed",
     "status": "resolved", "urgency": "low", "service": "api", "assignee_id": "alice", "first_assignee": "alice",
     "escalated": False, "noise_reason": "scheduled self-test, never actionable", "created_at": at(10, 6)},
    {"source": "pagerduty", "source_id": "q503", "number": 503, "title": "Disk usage high", "status": "resolved",
     "urgency": "high", "service": "ingest", "assignee_id": "alice", "first_assignee": "alice", "escalated": True,
     "escalation_count": 1, "escalated_to": ["bob"], "created_at": at(9, 3), "ack_latency_sec": 900},
    {"source": "pagerduty", "source_id": "q499", "number": 499, "title": "API latency high", "status": "resolved",
     "urgency": "high", "service": "api", "assignee_id": "bob", "first_assignee": "bob", "escalated": False,
     "created_at": at(3, 4), "ack_latency_sec": 300},
]

SHIFTS = [
    {"source": "pagerduty", "schedule_id": "PEXAMPLE2", "level": 1, "member_id": "alice", "member_raw": "Alice Anders",
     "starts_at": at(9, 14), "ends_at": at(16, 14)},
    {"source": "pagerduty", "schedule_id": "PEXAMPLE2", "level": 1, "member_id": "bob", "member_raw": "Bob Brown",
     "starts_at": at(2, 14), "ends_at": at(9, 14)},
    {"source": "pagerduty", "schedule_id": "PEXAMPLE2", "level": 1, "member_id": "carol", "member_raw": "Carol Quill",
     "starts_at": at(16, 14), "ends_at": at(23, 14)},
]

MONITORS = [
    {"source": "datadog", "source_id": "m1", "name": "API p95 latency", "status": "alert", "type": "metric alert",
     "last_triggered": at(11, 13)},
    {"source": "datadog", "source_id": "m2", "name": "Disk usage", "status": "ok", "type": "metric alert",
     "muted_until": at(12, 10)},
    {"source": "datadog", "source_id": "m3", "name": "Queue depth", "status": "warn", "type": "metric alert"},
    {"source": "datadog", "source_id": "m4", "name": "Cert expiry", "status": "ok", "type": "metric alert",
     "muted_until": at(1, month=6)},
]

SLOS = [
    {"source": "datadog", "source_id": "s1:30d", "ts": at(5), "name": "API availability", "scope": "us",
     "timeframe": "30d", "target_pct": 99.9, "sli_value": 99.95, "budget_remaining_pct": 20.0},
    {"source": "datadog", "source_id": "s1:30d", "ts": at(11, 14), "name": "API availability", "scope": "us",
     "timeframe": "30d", "target_pct": 99.9, "sli_value": 99.89, "budget_remaining_pct": -5.0},
    {"source": "datadog", "source_id": "s2:30d", "ts": at(5), "name": "Ingest freshness", "scope": "us",
     "timeframe": "30d", "target_pct": 99.0, "sli_value": 99.6, "budget_remaining_pct": 50.0},
    {"source": "datadog", "source_id": "s2:30d", "ts": at(11, 14), "name": "Ingest freshness", "scope": "us",
     "timeframe": "30d", "target_pct": 99.0, "sli_value": 99.4, "budget_remaining_pct": 40.0},
]

P95 = [200, 210, 190, 205, 200, 195, 210, 205, 200, 320]
METRICS = [{"source": "datadog", "key": "api_p95_ms", "ts": at(2 + i, 12), "dims_json": "{}", "value": float(v),
            "unit": "ms"} for i, v in enumerate(P95)]

CHAT = [
    {"source": "slack", "channel_id": "CEXAMPLE001", "channel_key": "team", "scope": "internal", "ts": "1.1",
     "is_reply": False, "user_id": "alice", "user_raw": "UALICE", "is_bot": False,
     "text": "Shipping ENG-105 behind a flag tomorrow", "reply_count": 1, "posted_at": at(10, 16),
     "permalink": "https://chat.example.com/p1"},
    {"source": "slack", "channel_id": "CEXAMPLE001", "channel_key": "team", "scope": "internal", "ts": "1.2",
     "thread_ts": "1.1", "is_reply": True, "user_id": "carol", "user_raw": "UCAROL", "is_bot": False,
     "text": "Nice, I will watch the dashboards", "reply_count": 0, "posted_at": at(10, 17)},
    {"source": "slack", "channel_id": "CEXAMPLE002", "channel_key": "triage", "scope": "cross-team", "ts": "2.1",
     "is_reply": False, "user_id": None, "user_raw": "UOTHER", "is_bot": False,
     "text": "Can someone look at the export numbers for Hooli?", "reply_count": 0, "posted_at": at(10, 18),
     "permalink": "https://chat.example.com/p2"},
    {"source": "slack", "channel_id": "CEXAMPLE003", "channel_key": "alerts", "scope": "members", "ts": "3.1",
     "is_reply": False, "user_id": None, "user_raw": "BOT", "is_bot": True, "text": "API p95 latency alert",
     "reply_count": 0, "posted_at": at(11, 13)},
]

RUNS = [("github", "ok", None), ("linear", "ok", None), ("slack", "ok", None), ("pagerduty", "ok", None),
        ("datadog", "partial", "metric:api_5xx")]


def build(tmp_path):
    """Seed a home and return it. The store is closed on return."""
    home_dir = tmp_path / "home"
    assert cli.main(["--home", str(home_dir), "init", "--example"]) == 0
    h = homemod.resolve(str(home_dir))
    conn = db.connect(h.db_path)
    db.migrate(conn)
    _insert(conn, "work_items", WORK_ITEMS)
    _insert(conn, "projects", PROJECTS)
    _insert(conn, "project_date_changes", DATE_CHANGES)
    _insert(conn, "work_cycles", CYCLES)
    _insert(conn, "code_reviews", REVIEWS)
    _insert(conn, "code_merged", MERGED)
    _insert(conn, "pages", PAGES)
    _insert(conn, "oncall_shifts", SHIFTS)
    _insert(conn, "monitors", MONITORS)
    _insert(conn, "slos", SLOS)
    _insert(conn, "metric_points", METRICS)
    _insert(conn, "chat_messages", CHAT)
    for source, status, failed in RUNS:
        fin = AS_OF - timedelta(hours=1)
        db.record_run(conn, run_id=f"r-{source}", source=source, unit="*", status=status,
                      started_at=fin - timedelta(minutes=2), finished_at=fin, rows=10)
        if failed:
            db.record_run(conn, run_id=f"r-{source}", source=source, unit=failed, status="error",
                          started_at=fin - timedelta(minutes=2), finished_at=fin, rows=0, error="HTTP 500")

    roster = {"alice": "alice", "bob": "bob", "carol": "carol", "erin": "erin"}.get
    intake.add(h, flag="signal", text="Hooli asked about the export ETA", now=at(10, 17), tz=TZ, issues=["ENG-112"])
    intake.add(h, flag="risk", text="Vendor SDK is deprecated in April", now=at(9, 15), tz=TZ)
    intake.add(h, flag="decision", text="Ship CSV export behind a flag first", now=at(9, 16), tz=TZ,
               issues=["ENG-101"], people=["alice"], resolve_person=roster)
    intake.add(h, flag="kudos", text="Untangled the auth migration review backlog", now=at(10, 20), tz=TZ,
               people=["carol"], resolve_person=roster)
    cost = intake.build_cost(metric="hours_per_week", value=6, source="support lead",
                             baseline_date=date(2026, 3, 2), today=date(2026, 3, 9))
    intake.add(h, flag="cost", text="Manual report reruns after timeouts", now=at(9, 18), tz=TZ,
               issues=["ENG-102"], cost=cost)
    old = intake.add(h, flag="context", text="Offsite planning happened", now=at(2, 15), tz=TZ)
    intake.consume(h, [old["id"]], by="radar", period="2026-03-02", now=at(2, 16))
    intake.sync(conn, h, TZ)

    beliefs.add(conn, "risk", {"title": "Single person knows the ingest deploy", "severity": "high",
                               "owner_id": "bob"}, now=at(1), review_by=date(2026, 3, 10))
    beliefs.add(conn, "risk", {"title": "An expired worry"}, now=at(1), expires_at=at(5))
    beliefs.add(conn, "commitment", {"title": "API v2 beta for Initech", "stakeholder": "Initech",
                                     "owner_id": "carol", "due_date": date(2026, 3, 6)}, now=at(1))
    beliefs.add(conn, "prediction", {"statement": "Query engine migration lands by its target",
                                     "probability": 0.6, "resolve_by": date(2026, 3, 10)}, now=at(1))
    p = beliefs.add(conn, "prediction", {"statement": "Cycle 11 closes above 80%", "probability": 0.8}, now=at(1))
    beliefs.resolve(conn, p["id"], "resolved", outcome=True, now=at(2))
    beliefs.add(conn, "team_state", {"aspect": "time_off", "value": "out 16-18 March", "member_id": "alice"},
                now=at(1), expires_at=at(19))

    d1 = dl.add(conn, assignee="bob", action="Write the ingest runbook", now=at(2), tz=TZ, resolve=roster,
                due=date(2026, 3, 6), issue="ENG-107")
    dl.add(conn, assignee="alice", action="Share the cache warmup plan", now=at(8), tz=TZ, resolve=roster,
           due=date(2026, 3, 11), issue="ENG-105")
    assert d1["id"]
    conn.close()

    ooo.add(h, "alice", "Talked about the migration.", on=date(2026, 3, 4),
            summary={"action_items": [{"owner": "dana", "text": "Book the design review", "done": False}],
                     "themes": ["Migration scope"], "concerns": ["Stretched thin"]})
    return h


def ctx_for(h, as_of=AS_OF, conn=None):
    cfg = load(h.config)
    conn = conn or db.connect(h.db_path)
    return Ctx(conn=conn, cfg=cfg, home=h, as_of=as_of)


def save_prior_week(h):
    from em_harness import snapshots

    c = ctx_for(h)  # as of this week: a past week gets no point-in-time figures
    try:
        snapshots.save(c.conn, PREV, snapshots.compute(c, PREV), now=c.as_of)
    finally:
        c.conn.close()


def dumps(obj) -> str:
    from em_harness.context.base import plain

    return json.dumps(plain(obj), indent=2, sort_keys=True) + "\n"
