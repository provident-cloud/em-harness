"""Golden files for every context on the synthetic seeded store.

Regenerate after an intended change with:  EMH_UPDATE_GOLDEN=1 pytest tests/test_context_golden.py
then read the diff: it is the change in what skills will see.
"""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path

import pytest
from datetime import timedelta
import yaml

import context_seed as seed
from em_harness import cli

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
CASES = {
    "radar": ["radar"],
    "radar_standup": ["radar", "--mode", "standup"],
    "radar_check": ["radar", "--mode", "check"],
    "radar_close": ["radar", "--mode", "close"],
    "radar_review": ["radar", "--mode", "review"],
    "backlog_review": ["backlog", "--mode", "review"],
    "backlog_triage": ["backlog", "--mode", "triage"],
    "backlog_health": ["backlog", "--mode", "health"],
    "backlog_plan": ["backlog", "--mode", "plan", "--capacity", "6"],
    "capacity": ["capacity"],
    "group_board": ["group-board"],
    "one_on_one": ["one-on-one", "--member", "alice"],
    "one_on_one_all": ["one-on-one", "--member", "all"],
    "team_weekly": ["team-weekly"],
    "weekly_win": ["weekly-win"],
    "ritual_kickoff": ["ritual", "--mode", "kickoff"],
    "ritual_sync": ["ritual", "--mode", "sync", "--group", "query engine"],
    "ritual_wrapup": ["ritual", "--mode", "wrapup"],
}


def run(home, *args) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["--home", str(home), *args])
    return rc, buf.getvalue()


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("golden")
    with redirect_stdout(io.StringIO()):
        h = seed.build(tmp)
    seed.save_prior_week(h)
    for key, factors in (("ENG-115", ("3", "3", "2", "3")), ("ENG-106", ("5", "4", "3", "4")),
                         ("ENG-114", ("1", "1", "1", "2"))):
        rc, _ = run(h.root, "backlog", "score", key, "--impact", factors[0], "--urgency", factors[1],
                    "--alignment", factors[2], "--effort", factors[3], "--as-of", seed.AS_OF.isoformat(),
                    *(("--source", "gardener") if key == "ENG-115" else ()))
        assert rc == 0
    # Bookkeeping: a morning scan, then a watch-list entry and a gardener run after it.
    morning = (seed.AS_OF - timedelta(minutes=30)).isoformat()
    for args in (("radar", "record", "--mode", "scan", "--as-of", morning),
                 ("backlog", "watch", "add", "ENG-107", "--hint", "9", "--reason", "flaky ingest keeps paging",
                  "--as-of", morning),
                 ("backlog", "run", "record", "--mode", "triage", "--processed", "3", "--model", "light",
                  "--as-of", (seed.AS_OF - timedelta(minutes=20)).isoformat())):
        rc, _ = run(h.root, *args)
        assert rc == 0
    return h


@pytest.mark.parametrize("name", sorted(CASES))
def test_golden(seeded, name):
    rc, out = run(seeded.root, "context", *CASES[name], "--format", "json", "--as-of", seed.AS_OF.isoformat())
    assert rc == 0
    assert str(seeded.root) not in out
    doc = json.loads(out)
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    path = GOLDEN / f"{name}.json"
    if os.environ.get("EMH_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert path.exists(), f"missing golden file {path.name}; run with EMH_UPDATE_GOLDEN=1"
    assert text == path.read_text(), f"{name} context changed; regenerate with EMH_UPDATE_GOLDEN=1 if intended"


@pytest.mark.parametrize("name", sorted(CASES))
def test_markdown_renders_every_context(seeded, name):
    rc, out = run(seeded.root, "context", *CASES[name], "--as-of", seed.AS_OF.isoformat())
    assert rc == 0 and out.startswith("# ")
    assert "as of 2026-03-11T15:00:00Z" in out


def test_context_is_deterministic(seeded):
    a = run(seeded.root, "context", "radar", "--format", "json", "--as-of", seed.AS_OF.isoformat())[1]
    b = run(seeded.root, "context", "radar", "--format", "json", "--as-of", seed.AS_OF.isoformat())[1]
    assert a == b


def test_bad_arguments(seeded, capsys):
    t = seed.AS_OF.isoformat()
    assert run(seeded.root, "context", "one-on-one", "--as-of", t)[0] == 1
    assert run(seeded.root, "context", "one-on-one", "--member", "frank", "--as-of", t)[0] == 1
    assert run(seeded.root, "context", "ritual", "--mode", "sync", "--as-of", t)[0] == 1
    assert run(seeded.root, "context", "ritual", "--mode", "sync", "--group", "nope", "--as-of", t)[0] == 1
    assert run(seeded.root, "context", "backlog", "--mode", "groom", "--as-of", t)[0] == 1
    assert "needs --capacity" in run(seeded.root, "context", "backlog", "--mode", "plan", "--format", "json",
                                     "--as-of", t)[1]
    assert run(seeded.root, "backlog", "score", "ENG-404", "--impact", "1", "--urgency", "1", "--alignment", "1",
               "--effort", "1")[0] == 1
    assert run(seeded.root, "backlog", "score", "ENG-115", "--impact", "9", "--urgency", "1", "--alignment", "1",
               "--effort", "1")[0] == 1


# --------------------------------------------------------------------------- availability


def _without(home, *sections):
    raw = yaml.safe_load((home / "config" / "harness.yaml").read_text())
    for s in sections:
        raw["sources"].pop(s)
    if "chat" in sections:
        raw["publish"]["targets"] = [t for t in raw["publish"]["targets"] if t["kind"] != "chat"]
    (home / "config" / "harness.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))


def test_unconfigured_sources_mark_sections_unavailable(tmp_path):
    with redirect_stdout(io.StringIO()):
        h = seed.build(tmp_path)
    _without(h.root, "paging", "observability", "chat")
    rc, out = run(h.root, "context", "team-weekly", "--format", "json", "--as-of", seed.AS_OF.isoformat())
    doc = json.loads(out)
    assert doc["ops"] == {"available": False, "reason": "no configured source fills pages"}
    assert doc["reliability"]["available"] is False
    assert {u["section"] for u in doc["unavailable"]} == {"ops", "reliability"}
    assert "pages_total" not in doc["this_week"] and doc["work"]["available"] is True
    rc, out = run(h.root, "context", "radar", "--format", "json", "--as-of", seed.AS_OF.isoformat())
    radar = json.loads(out)
    assert radar["chat"]["available"] is False
    assert not [i for t in radar["tiers"] for i in t["items"] if i["kind"] in ("monitor", "slo")]


def test_failed_run_hides_its_tables_and_partial_is_flagged(tmp_path):
    from em_harness.storage import db
    from datetime import timedelta

    with redirect_stdout(io.StringIO()):
        h = seed.build(tmp_path)
    conn = db.connect(h.db_path)
    fin = seed.AS_OF - timedelta(minutes=30)
    db.record_run(conn, run_id="r2", source="pagerduty", unit="*", status="error", started_at=fin, finished_at=fin,
                  rows=0, error="HTTP 401")
    conn.close()
    doc = json.loads(run(h.root, "context", "team-weekly", "--format", "json", "--as-of", seed.AS_OF.isoformat())[1])
    assert doc["ops"]["available"] is False and "HTTP 401" in doc["ops"]["reason"]
    assert doc["reliability"]["partial"] == ["datadog:metric:api_5xx"]


def test_consumed_notes_and_expired_beliefs_drop_out(tmp_path):
    with redirect_stdout(io.StringIO()):
        seeded = seed.build(tmp_path)
    t = seed.AS_OF.isoformat()
    before = json.loads(run(seeded.root, "context", "radar", "--format", "json", "--as-of", t)[1])
    ids = [n["id"] for n in before["notes"]]
    assert len(ids) == 3 and before["consume"] == {"consumer": "radar", "period": "2026-03-11"}
    assert run(seeded.root, "note", "consume", "--by", "radar", "--period", "2026-03-11", ids[0])[0] == 0
    after = json.loads(run(seeded.root, "context", "radar", "--format", "json", "--as-of", t)[1])
    assert [n["id"] for n in after["notes"]] == ids[1:]
    assert "risk-1" in [r["id"] for r in after["beliefs"]["risks"]]
    assert run(seeded.root, "belief", "expire", "risk-1")[0] == 0
    after2 = json.loads(run(seeded.root, "context", "radar", "--format", "json", "--as-of", t)[1])
    assert "risk-1" not in [r["id"] for r in after2["beliefs"]["risks"]]


def test_principles_reach_only_the_contexts_they_apply_to(tmp_path):
    with redirect_stdout(io.StringIO()):
        h = seed.build(tmp_path)
    path = h.root / "config" / "harness.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["principles"] = [
        {"id": "one-project", "title": "One project per outcome",
         "rule": "Each outcome is one project with a short list of deliverables and a done state. " * 2,
         "why": "Parallel projects for the same work never finish.", "applies_to": ["backlog", "capacity"]},
        {"id": "everywhere", "title": "Applies everywhere", "rule": "Say what is missing."},
    ]
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    at = ("--as-of", seed.AS_OF.isoformat())
    _, out = run(h.root, "context", "backlog", "--format", "json", *at)
    assert [p["id"] for p in json.loads(out)["principles"]] == ["one-project", "everywhere"]
    _, out = run(h.root, "context", "radar", "--format", "json", *at)
    assert json.loads(out)["principles"] == [{"id": "everywhere", "title": "Applies everywhere",
                                              "rule": "Say what is missing."}]
    _, md = run(h.root, "context", "capacity", "--format", "md", *at)
    assert "- **One project per outcome** (one-project): " + ("Each outcome" ) in md
    assert "a done state. Each outcome is one project" in md   # never cut to a table cell
    assert "  - why: Parallel projects for the same work never finish." in md


def test_no_principles_means_no_section(seeded):
    _, out = run(seeded.root, "context", "radar", "--format", "json", "--as-of", seed.AS_OF.isoformat())
    assert "principles" not in json.loads(out)
