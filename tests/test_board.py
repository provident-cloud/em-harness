import json
from datetime import date, datetime, timezone

import duckdb
import pytest

from em_harness import board as bd
from em_harness import cli
from em_harness import home as homemod
from em_harness.storage import db

PROJECTS = [
    # name, source_id, status_type, rag, lead, secondary, group, progress, first, target, slip, moves, issues_open
    ("Public API v2", "p1", "started", "amber", "alice", "bob", "Platform", 0.42,
     date(2026, 3, 1), date(2026, 3, 20), 19, 2, 9),
    ("Query Engine", "p2", "started", "red", "carol", None, "Data", 0.1, date(2026, 2, 1), date(2026, 4, 1), 59, 3, 4),
    ("Dark Mode", "p3", "planned", "green", None, None, "Platform", None, None, date(2026, 5, 1), None, 0, 2),
    ("Old Billing", "p4", "completed", "done", "alice", None, "Platform", 1.0,
     date(2026, 1, 10), date(2026, 1, 20), 10, 1, 0),
]


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    db.migrate(c)
    _seed(c)
    yield c
    c.close()


def _seed(c):
    for name, sid, st, rag, lead, sec, grp, prog, first, target, slip, moves, open_ in PROJECTS:
        done = sid == "p4"
        c.execute("INSERT INTO projects (source, source_id, name, status, status_type, rag, rag_reason, lead_id, "
                  "lead_secondary_id, group_name, progress, first_target_date, target_date, slip_days, "
                  "target_date_moves, issues_open, completed_at, accuracy_days) "
                  "VALUES ('linear', ?, ?, ?, ?, ?, 'why', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  [sid, name, st.title(), st, rag, lead, sec, grp, prog, first, target, slip, moves, open_,
                   datetime(2026, 1, 25, tzinfo=timezone.utc) if done else None, 15 if done else None])
    c.execute("INSERT INTO project_milestones (source, source_id, project_source_id, name, sort_order, target_date, "
              "issues_total, issues_done, issues_open) VALUES "
              "('linear', 'm1', 'p1', 'Beta', 1, '2026-03-05', 5, 5, 0), "
              "('linear', 'm2', 'p1', 'GA', 2, '2026-03-20', 6, 2, 4), "
              "('linear', 'm3', 'p2', 'Spike', 1, NULL, 0, 0, 0)")
    for i, st in enumerate(["started", "unstarted", "completed"]):
        c.execute("INSERT INTO work_items (source, key, state_type, project_id) VALUES ('linear', ?, ?, 'p1')",
                  [f"ENG-{i}", st])


def test_board_rows(conn):
    b = bd.build(conn)
    names = [r["name"] for r in b["projects"]]
    assert names == ["Query Engine", "Public API v2", "Dark Mode"]  # red, amber, green; closed hidden
    api = b["projects"][1]
    assert api["pct"] == 42 and api["open_items"] == 2  # from work items, not the tracker's 9
    assert api["next_milestone"]["name"] == "GA"       # Beta is finished
    assert b["projects"][0]["open_items"] == 4 and b["projects"][0]["next_milestone"]["name"] == "Spike"
    assert b["projects"][2]["pct"] is None and b["projects"][2]["next_milestone"] is None
    cells = bd.cells(api)
    assert cells[0] == "AMBER" and "+19d" in cells and "2026-03-01" in cells and "GA (2026-03-20)" in cells


def test_filters_and_sections(conn):
    assert [r["name"] for r in bd.build(conn, group="platform")["projects"]] == ["Public API v2", "Dark Mode"]
    assert "Old Billing" in [r["name"] for r in bd.build(conn, include_closed=True)["projects"]]
    secs = dict(bd.sections(bd.build(conn)["projects"], "owner"))
    assert set(secs) == {"alice", "carol", "(none)"}


def test_accuracy_baseline(conn):
    b = bd.build(conn)
    assert [a["name"] for a in b["accuracy"]] == ["Old Billing"]
    assert b["baseline"] == {"projects": 1, "median_days_late": 15, "mean_days_late": 15.0,
                             "on_time_or_early": 0, "late": 1}


def test_markdown(conn):
    md = bd.markdown(bd.build(conn), "group", accuracy=True)
    assert "### Platform" in md and "### Data" in md and "| AMBER | Public API v2 |" in md
    assert "### Estimate accuracy" in md


def test_cli_formats(example_home, capsys):
    h = homemod.resolve(example_home)
    c = db.connect(h.db_path)
    db.migrate(c)
    _seed(c)
    c.close()
    home = str(example_home)
    assert cli.main(["--home", home, "board", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["projects"]) == 3
    assert cli.main(["--home", home, "board", "--by", "group", "--accuracy"]) == 0
    text = capsys.readouterr().out
    assert "== Platform" in text and "baseline: 1 project(s)" in text
    assert cli.main(["--home", home, "board", "--group", "Nope"]) == 0
    assert "no projects" in capsys.readouterr().out
