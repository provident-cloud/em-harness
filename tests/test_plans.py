import json
from datetime import datetime, timedelta, timezone

import pytest

from em_harness import home as homemod
from em_harness.plans import apply as applymod
from em_harness.plans import plan as planmod
from em_harness.storage import db
from em_harness.trackers.protocol import IssueView, TrackerWriteError, WriteResult

T0 = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
TRUSTED = {"derived_from_untrusted_text": False}


class StubWriter:
    """Records what apply asked for; answers reads from fixed values."""
    kind = "stub"

    def __init__(self, issue=None, fail=None, noop=()):
        self.requests, self.calls = [], []
        self.issue = issue or IssueView("ENG-1", "Backlog", "backlog", ["bug"], None)
        self.fail, self.noop = fail, set(noop)

    def get_issue(self, target):
        return self.issue

    def state_category(self, target, state):
        return {"done": "done", "won't do": "canceled"}.get(state.lower(), "todo")

    def run(self, action, target, params):
        self.calls.append((action, target, params))
        if self.fail:
            raise TrackerWriteError(self.fail)
        if target in self.noop:
            return WriteResult(False, {"changed": False}, [])
        req = {"method": "POST", "url": f"stub://{action}/{target}", "json": params}
        self.requests.append(req)
        return WriteResult(True, {"done": action}, [req])


def items():
    return [
        {"action": "add_labels", "target": "ENG-1", "params": {"labels": ["stale"]}, "provenance": TRUSTED,
         "rationale": "untouched for 30 days"},
        {"action": "comment", "target": "ENG-1", "params": {"body": "Is this still happening?"},
         "rationale": "the reporter's last message asked for a follow-up"},
        {"action": "set_state", "target": "ENG-2", "params": {"category": "canceled"}, "provenance": TRUSTED},
    ]


@pytest.fixture
def home(tmp_path):
    h = homemod.resolve(str(tmp_path / "home"))
    homemod.init(h)
    return h


def make(home, its=None, **kw):
    plan = planmod.new_plan("gardener", items() if its is None else its, now=T0, tracker="linear", **kw)
    return planmod.write(home, plan), plan


def test_new_plan_defaults_and_untrusted_by_default(home):
    path, plan = make(home)
    assert path.parent == home.data / "plans" and path.name == "20260310T120000Z-gardener.json"
    assert plan["id"] == path.stem and [i["id"] for i in plan["items"]] == ["i1", "i2", "i3"]
    assert [planmod.untrusted(i) for i in plan["items"]] == [False, True, False]
    assert plan["expires_at"] == "2026-03-17T12:00:00Z"
    assert planmod.load(path) == plan
    assert make(home)[0].name == "20260310T120000Z-gardener-2.json"


@pytest.mark.parametrize("bad, msg", [
    ({"action": "drop_table", "target": "x"}, "unknown 'drop_table'"),
    ({"action": "comment", "target": "ENG-1"}, "missing body"),
    ({"action": "set_state", "target": "ENG-1", "params": {"category": "done", "state": "Done"}}, "exactly one"),
    ({"action": "comment", "params": {"body": "x"}}, "target: required"),
    ({"action": "add_labels", "target": "ENG-1", "params": {"labels": ["a"], "color": "red"}}, "unknown color"),
    ({"action": "comment", "target": "ENG-1", "params": {"body": "x"}, "preconditions": [{"x": 1}]},
     "preconditions"),
])
def test_validation(bad, msg):
    with pytest.raises(planmod.PlanError, match=msg):
        planmod.new_plan("gardener", [bad], now=T0)


def test_blanket_approve_holds_untrusted_items(home):
    _, plan = make(home)
    done, held, unfilled = planmod.approve(plan, None, by="dana", now=T0)
    assert (done, held, unfilled) == (["i1", "i3"], ["i2"], [])
    assert plan["items"][1]["approval"] is None
    done, _, _ = planmod.approve(plan, ["i2"], by="dana", now=T0)
    assert done == ["i2"] and plan["items"][1]["approval"]["explicit"] is True


def test_approve_refuses_needs_expired_and_unknown(home):
    its = [{"action": "project_update", "target": "Search", "needs": ["body"], "provenance": TRUSTED}]
    _, plan = make(home, its)
    assert planmod.approve(plan, None, by="dana", now=T0) == ([], [], ["i1"])
    with pytest.raises(planmod.PlanError, match="still needs body"):
        planmod.approve(plan, ["i1"], by="dana", now=T0)
    with pytest.raises(planmod.PlanError, match="no item 'i9'"):
        planmod.approve(plan, ["i9"], by="dana", now=T0)
    with pytest.raises(planmod.PlanError, match="expired"):
        planmod.approve(plan, None, by="dana", now=T0 + timedelta(days=8))
    planmod.edit(plan, "i1", {"body": "On track."})
    assert planmod.approve(plan, None, by="dana", now=T0)[0] == ["i1"]


def test_edit_withdraws_approval_and_gate_catches_tampering(home):
    _, plan = make(home)
    planmod.approve(plan, ["i1", "i2"], by="dana", now=T0)
    planmod.edit(plan, "i2", {"body": "Reworded."})
    assert plan["items"][1]["approval"] is None and plan["items"][1]["status"] == "proposed"
    plan["items"][0]["params"]["labels"] = ["wontfix"]  # changed by hand after approval
    assert "changed after it was approved" in planmod.gate(plan, plan["items"][0], T0)
    with pytest.raises(planmod.PlanError, match="no param"):
        planmod.edit(plan, "i1", {"colour": "red"})


def test_hand_marked_approval_on_untrusted_item_is_not_enough(home):
    _, plan = make(home)
    it = plan["items"][1]
    it["approval"] = {"by": "dana", "at": "x", "digest": planmod.digest(it), "explicit": False}
    it["status"] = "approved"
    assert "untrusted" in planmod.gate(plan, it, T0)


def _apply(home, path, writer, now=T0 + timedelta(hours=1), **kw):
    plan = planmod.load(path)
    return applymod.apply(plan, path, writer, now=now, log=applymod.MutationLog(home.db_path), **kw)


def _rows(home):
    conn = db.connect(home.db_path, read_only=True)
    try:
        return conn.execute("SELECT item_id, action, result, actor FROM mutations ORDER BY ts, item_id").fetchall()
    finally:
        conn.close()


def test_apply_runs_only_approved_items_and_logs(home):
    path, plan = make(home)
    planmod.approve(plan, None, by="dana", now=T0)
    planmod.save(path, plan)
    w = StubWriter()
    out = {o.item_id: o for o in _apply(home, path, w)}
    assert out["i1"].result == "ok"
    assert out["i2"].result == "skipped" and out["i2"].detail == "not approved"
    assert out["i3"].result == "refused" and "live comment read" in out["i3"].detail
    assert [c[0] for c in w.calls] == ["add_labels"]
    assert _rows(home) == [("i1", "add_labels", "ok", "dana"), ("i3", "set_state", "refused", "dana")]
    saved = planmod.load(path)
    assert saved["items"][0]["status"] == "applied" and saved["items"][2]["status"] == "approved"


def test_reapply_is_a_noop(home):
    path, plan = make(home)
    planmod.approve(plan, ["i1"], by="dana", now=T0)
    planmod.save(path, plan)
    before = path.read_text()
    _apply(home, path, StubWriter())
    w = StubWriter()
    assert [o.result for o in _apply(home, path, w, only=["i1"])] == ["already"]
    path.write_text(before)  # even a stale plan file does not re-send: the mutation log wins
    assert [o.result for o in _apply(home, path, w, only=["i1"])] == ["already"]
    assert w.calls == [] and len(_rows(home)) == 1


def test_close_needs_comments_read_inside_the_plan_lifetime(home):
    path, plan = make(home)
    planmod.approve(plan, ["i3"], by="dana", now=T0)
    planmod.stamp_comments(plan, "i3", T0 - timedelta(hours=1))  # read before the plan existed
    planmod.save(path, plan)
    assert _apply(home, path, StubWriter(), only=["i3"])[0].result == "refused"
    plan = planmod.load(path)
    planmod.stamp_comments(plan, "i3", T0 + timedelta(minutes=5))
    planmod.save(path, plan)
    assert _apply(home, path, StubWriter(), only=["i3"])[0].result == "ok"


def test_close_by_state_name_is_guarded_too(home):
    its = [{"action": "set_state", "target": "ENG-4", "params": {"state": "Won't Do"}, "provenance": TRUSTED}]
    path, plan = make(home, its)
    planmod.approve(plan, None, by="dana", now=T0)
    planmod.save(path, plan)
    assert _apply(home, path, StubWriter())[0].result == "refused"


def test_preconditions_are_checked_live(home):
    its = [{"action": "add_labels", "target": "ENG-1", "params": {"labels": ["stale"]}, "provenance": TRUSTED,
            "preconditions": [{"state_category_in": ["triage"]}]},
           {"action": "remove_labels", "target": "ENG-1", "params": {"labels": ["bug"]}, "provenance": TRUSTED,
            "preconditions": [{"labels_include": ["bug"]}, {"labels_exclude": ["pinned"]}]}]
    path, plan = make(home, its)
    planmod.approve(plan, None, by="dana", now=T0)
    planmod.save(path, plan)
    out = _apply(home, path, StubWriter())
    assert out[0].result == "refused" and "state is backlog" in out[0].detail
    assert out[1].result == "ok"


def test_never_post_is_enforced_at_apply(home):
    its = [{"action": "project_update", "target": "Secret Thing", "params": {"body": "x"}, "provenance": TRUSTED}]
    path, plan = make(home, its)
    planmod.approve(plan, None, by="dana", now=T0)
    planmod.save(path, plan)
    out = _apply(home, path, StubWriter(), never_post=["secret thing"])
    assert out[0].result == "refused" and "never_post" in out[0].detail


def test_failure_marks_failed_and_can_retry(home):
    path, plan = make(home)
    planmod.approve(plan, ["i1"], by="dana", now=T0)
    planmod.save(path, plan)
    out = _apply(home, path, StubWriter(fail="no Linear issue 'ENG-1'"), only=["i1"])
    assert out[0].result == "error" and planmod.load(path)["items"][0]["status"] == "failed"
    assert _apply(home, path, StubWriter(), only=["i1"])[0].result == "ok"


def test_noop_counts_as_applied(home):
    path, plan = make(home)
    planmod.approve(plan, ["i1"], by="dana", now=T0)
    planmod.save(path, plan)
    assert _apply(home, path, StubWriter(noop={"ENG-1"}), only=["i1"])[0].result == "noop"
    assert _apply(home, path, StubWriter(), only=["i1"])[0].result == "already"


def test_dry_run_records_nothing(home):
    path, plan = make(home)
    planmod.approve(plan, ["i1"], by="dana", now=T0)
    planmod.save(path, plan)
    before = path.read_text()
    plan = planmod.load(path)
    out = applymod.apply(plan, None, StubWriter(), now=T0, dry_run=True, include_unapproved=True)
    assert [o.result for o in out] == ["dry_run", "dry_run", "refused"]
    assert path.read_text() == before and not home.db_path.exists()
    with pytest.raises(planmod.PlanError, match="only for a dry run"):
        applymod.apply(plan, None, StubWriter(), now=T0, include_unapproved=True)


def test_expired_plan_applies_nothing(home):
    path, plan = make(home)
    planmod.approve(plan, None, by="dana", now=T0)
    planmod.save(path, plan)
    w = StubWriter()
    out = _apply(home, path, w, now=T0 + timedelta(days=7))
    assert {o.result for o in out} == {"skipped"} and w.calls == []


def test_plan_file_is_plain_json(home):
    path, _ = make(home)
    raw = json.loads(path.read_text())
    assert raw["schema_version"] == 1 and raw["items"][0]["provenance"] == {
        "derived_from_untrusted_text": False, "skill": "gardener"}
