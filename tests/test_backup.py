import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from em_harness import backup as bk
from em_harness import cli
from em_harness import home as homemod
from em_harness.storage import db

T0 = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def home(example_home):
    h = homemod.resolve(example_home)
    conn = db.connect(h.db_path)
    db.migrate(conn)
    conn.execute("INSERT INTO delegations (id, assignee_id, action) VALUES ('d-0001', 'alice', 'Ship it')")
    conn.close()
    (h.data / "notes").mkdir(parents=True)
    (h.data / "notes" / "2026-03-04.jsonl").write_text('{"id": "n-1", "text": "hello"}\n')
    (h.data / "search-index").mkdir()
    (h.data / "search-index" / "vectors.json").write_text("{}")
    one = h.private / "one-on-one" / "alice"
    one.mkdir(parents=True)
    note = one / "2026-03-03.md"
    note.write_text("private words")
    note.chmod(0o600)
    return h


def test_create_copies_every_part_with_modes(home):
    out = bk.create(home, now=T0)
    snap = Path(out["path"])
    assert snap.name == "20260304-150000" and snap.parent == home.backups
    assert set(out["parts"]) == {"config", "store", "data", "private"}
    assert (snap / "config" / "harness.yaml").exists()
    assert (snap / "data" / "notes" / "2026-03-04.jsonl").exists()
    assert not (snap / "data" / "search-index").exists() and out["excluded"] == ["data/search-index"]
    assert (snap / "private").stat().st_mode & 0o777 == 0o700
    assert (snap / "private" / "one-on-one" / "alice" / "2026-03-03.md").stat().st_mode & 0o777 == 0o600
    assert snap.stat().st_mode & 0o777 == 0o700
    conn = duckdb.connect(str(snap / "store" / "harness.duckdb"), read_only=True)
    assert conn.execute("SELECT action FROM delegations").fetchall() == [("Ship it",)]
    conn.close()
    assert json.loads((snap / "backup.json").read_text())["store"].startswith("checkpoint")
    assert not list(home.backups.glob(".*.partial"))


def test_include_index_and_name_collisions(home):
    a = bk.create(home, now=T0)
    b = bk.create(home, now=T0, include_index=True)
    assert Path(b["path"]).name == "20260304-150000-1"
    assert (Path(b["path"]) / "data" / "search-index" / "vectors.json").exists() and b["excluded"] == []
    assert Path(a["path"]).exists()


def test_rotation_only_touches_snapshots(home):
    keepme = home.backups / "my-notes"
    keepme.mkdir()
    lookalike = home.backups / "20200101-000000"
    lookalike.mkdir()  # right name, no manifest: not ours
    for i in range(4):
        bk.create(home, now=T0 + timedelta(minutes=i), keep=2)
    names = sorted(p.name for p in home.backups.iterdir())
    assert names == ["20200101-000000", "20260304-150200", "20260304-150300", "my-notes"]


def test_refuses_backup_inside_a_copied_part(home):
    with pytest.raises(bk.BackupError, match="inside data/"):
        bk.create(home, dest_root=home.data / "snaps")


def test_restore_round_trip_and_refusals(home, tmp_path):
    snap = Path(bk.create(home, now=T0)["path"])
    target = tmp_path / "restored"
    out = bk.restore(snap, target)
    assert out["restored"] == ["config", "store", "data", "private"]
    assert (target / "private").stat().st_mode & 0o777 == 0o700 and (target / "backups").is_dir()
    assert (target / "data" / "notes" / "2026-03-04.jsonl").read_text().startswith('{"id": "n-1"')
    with pytest.raises(bk.BackupError, match="not empty"):
        bk.restore(snap, target)
    (target / "config" / "extra.yaml").write_text("x: 1")
    bk.restore(snap, target, force=True)
    assert not (target / "config" / "extra.yaml").exists()
    with pytest.raises(bk.BackupError, match="not a snapshot"):
        bk.restore(tmp_path, tmp_path / "other")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(bk.BackupError, match="git work tree"):
        bk.restore(snap, repo / "home")


@pytest.mark.parametrize("path,hit", [
    ("/Users/alice/Dropbox/emh", "Dropbox"),
    ("/Users/alice/Dropbox (Acme)/emh", "Dropbox (Acme)"),
    ("/Users/alice/Library/CloudStorage/GoogleDrive-alice@example.com/My Drive/emh", "CloudStorage"),
    ("/Users/alice/Library/Mobile Documents/com~apple~CloudDocs/emh", "Mobile Documents"),
    ("/Users/alice/OneDrive - Acme/emh", "OneDrive - Acme"),
    ("/Users/alice/.local/share/em-harness", None),
])
def test_synced_folder_heuristic(path, hit):
    assert bk.synced_folder(Path(path)) == hit


def test_cli_create_list_restore(home, tmp_path, capsys):
    h = str(home.root)
    dest = tmp_path / "Dropbox" / "emh-backups"
    assert cli.main(["--home", h, "backup", "--to", str(dest), "--keep", "1"]) == 0
    cap = capsys.readouterr()
    assert "cloud-synced" in cap.err and "left out data/search-index" in cap.out
    assert cli.main(["--home", h, "backup", "create", "--to", str(dest), "--keep", "1", "--json"]) == 0
    made = json.loads(capsys.readouterr().out)
    assert len(made["removed"]) == 1
    assert cli.main(["--home", h, "backup", "list", "--to", str(dest), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1 and listed[0]["path"] == made["path"]
    assert cli.main(["--home", h, "backup", "restore", made["path"], "--into", h]) == 1
    assert "not empty" in capsys.readouterr().err
    assert cli.main(["--home", h, "backup", "restore", made["path"], "--into", str(tmp_path / "fresh")]) == 0
    assert cli.main(["--home", str(tmp_path / "fresh"), "config", "validate"]) == 0
