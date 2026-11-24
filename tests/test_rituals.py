"""`emh ritual capture`: outcome parsing, all-or-nothing checks, idempotency."""
import json

from em_harness import cli, home as homemod
from em_harness.rituals import parse

OUTCOMES = """\
# Wrap-up outcomes

## Decisions
- Ship the export behind a flag first (ENG-123) @alice
## Risks
- [ ] Vendor change may slip the import work @bob
## Kudos
- @carol untangled the flaky deploy check
  and wrote it up for the team
## Action items
- @bob: draft the rollout note for ENG-124, due friday
- [x] @alice: already handled
- [risk] Staging capacity is tight next week
"""

AS_OF = "2026-03-11T15:00:00Z"   # a Wednesday


def run(home, *argv):
    return cli.main(["--home", str(home), "ritual", "capture", *argv, "--as-of", AS_OF])


def test_parse_sections_flags_people_and_due():
    out, warnings = parse(OUTCOMES)
    assert [o.flag for o in out] == ["decision", "risk", "kudos", "action", "action", "risk"]
    dec, risk, kudos, act, done, override = out
    assert dec.issues == ["ENG-123"] and dec.people == ["alice"] and dec.text.endswith("(ENG-123) alice")
    assert kudos.text == "carol untangled the flaky deploy check and wrote it up for the team"
    assert act.owner == "bob" and act.due == "friday" and act.issues == ["ENG-124"]
    assert act.text == "draft the rollout note for ENG-124"
    assert done.done is True
    assert override.flag == "risk" and override.people == []
    assert warnings == []


def test_bullets_outside_a_known_heading_are_reported():
    out, warnings = parse("## Agenda\n- talk about things\n")
    assert out == [] and "ignored" in warnings[0]


def test_capture_writes_notes_and_delegations(example_home, tmp_path, capsys):
    f = tmp_path / "out.md"
    f.write_text(OUTCOMES)
    assert run(example_home, "wrapup", "--file", str(f), "--json") == 0
    res = json.loads(capsys.readouterr().out)
    assert [n["flag"] for n in res["notes"]] == ["decision", "risk", "kudos", "risk"]
    assert all("ritual:wrapup" in n["tags"] for n in res["notes"])
    assert res["notes"][2]["person_ids"] == ["carol"]
    (d,) = res["delegations"]
    assert d["assignee_id"] == "bob" and d["issue_key"] == "ENG-124" and d["due_date"] == "2026-03-13"
    assert d["source"] == "ritual:wrapup"
    assert res["skipped"][0]["reason"] == "already done"
    h = homemod.resolve(str(example_home))
    assert (h.data / "briefs" / "rituals" / "2026-03-11-wrapup-outcomes.md").read_text() == OUTCOMES

    assert cli.main(["--home", str(example_home), "note", "list", "--flag", "kudos", "--json",
                     "--as-of", AS_OF]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    # the same list again is refused, and nothing new is written
    assert run(example_home, "wrapup", "--file", str(f)) == 1
    assert "already captured" in capsys.readouterr().err
    assert run(example_home, "wrapup", "--file", str(f), "--force") == 0


def test_invalid_action_items_stop_the_whole_capture(example_home, tmp_path, capsys):
    f = tmp_path / "bad.md"
    f.write_text("## Decisions\n- keep the cache\n## Action items\n- write the doc\n"
                 "- @zed: unknown owner\n- @bob: thing, due someday\n")
    assert run(example_home, "kickoff", "--file", str(f)) == 1
    errs = capsys.readouterr().err
    assert "has no owner" in errs and "'zed' is not on the roster" in errs and "cannot read due date" in errs
    assert "nothing was recorded" in errs
    assert cli.main(["--home", str(example_home), "note", "list", "--json", "--as-of", AS_OF]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_dry_run_writes_nothing(example_home, tmp_path, capsys):
    f = tmp_path / "out.md"
    f.write_text(OUTCOMES)
    assert run(example_home, "sync", "--group", "Search", "--file", str(f), "--dry-run") == 0
    out = capsys.readouterr().out
    assert "would record 4 note(s) and 1 delegation(s)" in out
    h = homemod.resolve(str(example_home))
    assert not (h.data / "rituals" / "captured.jsonl").exists()
