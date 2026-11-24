import json
from datetime import datetime, timezone

import pytest

import context_seed as seed
from em_harness import cli, snapshots
from em_harness.scoring import weekly as wk


@pytest.fixture
def h(tmp_path):
    return seed.build(tmp_path)


@pytest.mark.parametrize("title, labels, expected", [
    ("feat(api): add export", [], ("feat", "prefix")),
    ("docs: readme", [], ("chore", "prefix")),
    ("perf!: faster joins", [], ("perf", "prefix")),
    ("Timeout on page", ["Bug"], ("fix", "label")),
    ("Timeout on page", ["Defect"], ("fix", "label")),
    ("Make queries faster", [], ("perf", "keyword")),
    ("Add SSO support", [], ("feat", "keyword")),
    ("Quarterly planning", [], ("chore", "default")),
    (None, [], ("chore", "default")),
])
def test_categorize(title, labels, expected):
    assert wk.categorize(title, labels, category_labels={"Defect": "fix"}, semantic_labels={"bug": "Bug"}) == expected


def test_breakdown_and_chart():
    b = wk.breakdown(["feat", "feat", "fix", "chore"])
    assert b["counts"]["feat"] == 2 and b["customer_facing_pct"] == 75 and b["overhead_pct"] == 25
    assert wk.breakdown([])["customer_facing_pct"] is None
    rows = wk.bar_chart(b["counts"], width=10)
    assert rows[0].startswith("feat") and rows[0].count(wk.BLOCK) == 10 and len(rows) == 3
    assert wk.bar_chart({c: 0 for c in wk.CATEGORIES}) == []


@pytest.mark.parametrize("this, prev, expected", [(7, 4, 75), (1, 6, -83), (5, 5, None), (3, 0, None),
                                                  (None, 3, None), (3, None, None)])
def test_wow(this, prev, expected):
    assert wk.wow(this, prev) == expected


def test_compare_directions():
    rows = {r["key"]: r for r in wk.compare({"prs_merged": 5, "pages_total": 1, "oncall_primary": ["a"]},
                                            {"prs_merged": 4, "pages_total": 3})}
    assert rows["prs_merged"]["direction"] == "better" and rows["pages_total"]["direction"] == "better"
    assert rows["pages_total"]["change_pct"] == -67 and "oncall_primary" not in rows


def test_roster_order_ties():
    rows = [{"member": "b", "items_done": 1, "changes_merged": 1, "changes_open": 0},
            {"member": "a", "items_done": 2, "changes_merged": 0, "changes_open": 0},
            {"member": "c", "items_done": 0, "changes_merged": 2, "changes_open": 3}]
    assert [r["member"] for r in wk.roster_order(rows)] == ["c", "a", "b"]


def test_compute_current_week(h):
    c = seed.ctx_for(h)
    try:
        m = snapshots.compute(c, seed.WEEK)
    finally:
        c.conn.close()
    assert m["prs_merged"] == 4 and m["prs_by_author"] == {"alice": 3, "bob": 1}
    # ENG-101 and ENG-102 count; ENG-104 is a lane label; ENG-117 belongs to a former member.
    assert m["items_completed"] == 2 and m["items_excluded_label"] == 1 and m["items_external"] == 1
    assert m["work_breakdown"]["feat"] == 1 and m["work_breakdown"]["fix"] == 1
    # Page 503 fired late Sunday local time, so it belongs to the week before.
    assert m["pages_total"] == 2 and m["pages_genuine"] == 1 and m["pages_escalated"] == 1
    assert m["oncall_primary"] == ["alice", "bob"]
    assert m["slo_budget_min_pct"] == -5.0
    assert m["open_prs_total"] == 4 and m["monitors_firing"] == 2 and m["monitors_muted"] == 2
    assert m["metric.api_p95_ms.max"] == 320.0
    assert m["wip_over_limit"] == 1


def test_prior_week_has_no_point_in_time_figures(h):
    seed.save_prior_week(h)
    c = seed.ctx_for(h)
    try:
        prev = snapshots.load(c.conn, seed.PREV)
        assert snapshots.previous(c.conn, seed.WEEK) == prev
        assert snapshots.load(c.conn, "2026-W01") is None
    finally:
        c.conn.close()
    assert prev["items_completed"] == 1 and prev["prs_merged"] == 2 and prev["pages_total"] == 2
    assert "open_prs_total" not in prev and "monitors_firing" not in prev
    assert prev["work_breakdown"]["refactor"] == 1


def test_manual_values_survive_recompute(h, capsys):
    base = ["--home", str(h.root), "snapshot"]
    assert cli.main(base + ["set", "--week", seed.WEEK, "interrupts_human", "7"]) == 0
    assert cli.main(base + ["set", "--week", seed.WEEK, "x", "not json"]) == 1
    assert cli.main(base + ["save", "--week", seed.WEEK, "--as-of", seed.AS_OF.isoformat()]) == 0
    assert cli.main(base + ["save", "--week", seed.WEEK, "--as-of", seed.AS_OF.isoformat()]) == 0
    capsys.readouterr()
    assert cli.main(base + ["show", "--week", seed.WEEK, "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["interrupts_human"] == 7 and snap["prs_merged"] == 4
    seed.save_prior_week(h)
    assert cli.main(base + ["compare", "--week", seed.WEEK, "--json"]) == 0
    rows = {r["key"]: r for r in json.loads(capsys.readouterr().out)["rows"]}
    assert rows["prs_merged"] == {"key": "prs_merged", "this_week": 4, "prev_week": 2, "change_pct": 100,
                                  "direction": "better"}
    assert cli.main(base + ["show", "--week", "2026-W01"]) == 1
    assert cli.main(base + ["save", "--week", "2026-1"]) == 1
