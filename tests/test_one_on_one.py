import io
import json
import stat
from datetime import date

import duckdb
import pytest

from em_harness import cli, home as homemod
from em_harness.notes import one_on_one as ooo
from em_harness.storage import db

SUMMARY = {
    "action_items": [{"owner": "dana", "text": "Book the design review", "done": False},
                     {"owner": "alice", "text": "Write up the cache plan", "done": True},
                     "Share the on-call doc"],
    "themes": ["Scope of the migration", " "],
    "concerns": ["Feels stretched across two projects"],
    "growth": {"strengths": ["Clear written plans"], "development": ["Delegating reviews"]},
    "wins": [], "quotes": [],
}


@pytest.fixture
def h(tmp_path):
    home = homemod.resolve(str(tmp_path / "home"))
    homemod.init(home)
    return home


def _mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def test_add_writes_private_files_and_never_overwrites(h):
    p1 = ooo.add(h, "alice", "Talked about the migration.", on=date(2026, 3, 4), summary=SUMMARY)
    p2 = ooo.add(h, "alice", "Follow-up chat.", on=date(2026, 3, 4))
    assert p1.name == "2026-03-04.md" and p2.name == "2026-03-04-2.md"
    assert "Talked about the migration." in p1.read_text()
    d = ooo.member_dir(h, "alice")
    assert _mode(d) == 0o700 and _mode(d.parent) == 0o700
    assert _mode(p1) == 0o600 and _mode(p1.with_suffix(".json")) == 0o600
    with pytest.raises(ooo.OneOnOneError, match="empty"):
        ooo.add(h, "alice", "  ", on=date(2026, 3, 4))


def test_summary_validation():
    with pytest.raises(ooo.OneOnOneError, match="unknown key"):
        ooo.validate_summary({"transcript": "x"})
    with pytest.raises(ooo.OneOnOneError, match="needs text"):
        ooo.validate_summary({"action_items": [{"owner": "x"}]})
    with pytest.raises(ooo.OneOnOneError, match="list of strings"):
        ooo.validate_summary({"themes": "one"})
    s = ooo.validate_summary(SUMMARY)
    assert s["themes"] == ["Scope of the migration"]
    assert s["action_items"][2] == {"owner": None, "text": "Share the on-call doc", "done": False}


def test_latest_exposes_only_open_items_and_themes(h):
    assert ooo.latest(h, "alice", today=date(2026, 3, 10)) is None
    ooo.add(h, "alice", "older", on=date(2026, 2, 20), summary={"themes": ["old"]})
    ooo.add(h, "alice", "newer", on=date(2026, 3, 4), summary=SUMMARY)
    ooo.add(h, "alice", "no summary yet", on=date(2026, 3, 9))
    out = ooo.latest(h, "alice", today=date(2026, 3, 10))
    assert set(out) == {"member", "date", "session", "days_ago", "open_action_items", "themes"}
    assert out["date"] == "2026-03-04" and out["days_ago"] == 6
    assert [a["text"] for a in out["open_action_items"]] == ["Book the design review", "Share the on-call doc"]
    assert "Feels stretched" not in json.dumps(out)


def test_list_has_no_content(h):
    ooo.add(h, "alice", "secret words", on=date(2026, 3, 4), summary=SUMMARY)
    rows = ooo.list_(h, "alice")
    assert rows[0]["counts"] == {"action_items": 3, "open_action_items": 2, "themes": 1}
    assert "secret" not in json.dumps(rows)


def test_nothing_reaches_the_store(example_home, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("A private transcript about growth."))
    assert cli.main(["--home", str(example_home), "1on1", "note", "add", "@alice", "--stdin",
                     "--date", "2026-03-04"]) == 0
    assert "private transcript" not in capsys.readouterr().out
    assert cli.main(["--home", str(example_home), "db", "init"]) == 0
    conn = duckdb.connect(str(homemod.resolve(str(example_home)).db_path), read_only=True)
    try:
        for (t,) in conn.execute("SELECT table_name FROM information_schema.tables").fetchall():
            for (col,) in conn.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ? "
                    "AND data_type = 'VARCHAR'", [t]).fetchall():
                assert conn.execute(f'SELECT count(*) FROM "{t}" WHERE "{col}" ILIKE ?',
                                    ["%private transcript%"]).fetchone()[0] == 0
    finally:
        conn.close()


def test_cli(example_home, tmp_path, capsys):
    base = ["--home", str(example_home), "1on1", "note"]
    transcript = tmp_path / "t.txt"
    transcript.write_text("We talked.")
    summary = tmp_path / "s.json"
    summary.write_text(json.dumps(SUMMARY))
    assert cli.main(base + ["add", "carol", "--file", str(transcript), "--summary", str(summary),
                            "--date", "2026-03-04"]) == 0
    assert "3 action items, 1 themes" in capsys.readouterr().out
    assert cli.main(base + ["add", "dana", "--file", str(transcript)]) == 1  # the manager has no 1:1 file
    assert cli.main(base + ["add", "zed", "--file", str(transcript)]) == 1
    capsys.readouterr()
    assert cli.main(base + ["latest", "carol", "--json", "--as-of", "2026-03-05T12:00:00Z"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["days_ago"] == 1 and len(out["open_action_items"]) == 2
    assert cli.main(base + ["list", "carol", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["has_summary"] is True
