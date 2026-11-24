import stat

import pytest

from em_harness import home


def test_env_var_wins(tmp_path, monkeypatch):
    monkeypatch.setenv(home.ENV_VAR, str(tmp_path / "h"))
    assert home.resolve().root == (tmp_path / "h").resolve()


def test_explicit_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv(home.ENV_VAR, str(tmp_path / "env"))
    assert home.resolve(tmp_path / "flag").root == (tmp_path / "flag").resolve()


def test_default_uses_xdg(tmp_path, monkeypatch):
    monkeypatch.delenv(home.ENV_VAR, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert home.resolve().root == (tmp_path / "em-harness").resolve()


def test_init_creates_layout(tmp_path):
    h = home.resolve(tmp_path / "inst")
    created = home.init(h)
    for d in h.dirs():
        assert d.is_dir()
    assert h.denylist.exists() and h.denylist in created
    assert stat.S_IMODE(h.private.stat().st_mode) == 0o700


def test_init_is_idempotent_and_keeps_denylist(tmp_path):
    h = home.resolve(tmp_path / "inst")
    home.init(h)
    h.denylist.write_text("someterm\n")
    assert home.init(h) == []
    assert h.denylist.read_text() == "someterm\n"


def test_init_refuses_home_inside_a_repo(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    h = home.resolve(tmp_path / "repo" / "instance")
    with pytest.raises(home.HomeInsideRepo):
        home.init(h)
    assert not h.root.exists()


def test_pointer_file_used_when_env_unset(tmp_path, monkeypatch):
    monkeypatch.delenv(home.ENV_VAR, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert home.read_pointer() is None
    p = home.write_pointer(tmp_path / "chosen")
    assert p == home.pointer_file() and p.read_text().strip() == str(tmp_path / "chosen")
    assert home.resolve().root == (tmp_path / "chosen").resolve()
    monkeypatch.setenv(home.ENV_VAR, str(tmp_path / "env"))
    assert home.resolve().root == (tmp_path / "env").resolve()
    monkeypatch.delenv(home.ENV_VAR)
    assert home.clear_pointer() and not home.clear_pointer()
    assert home.resolve().root == (tmp_path / "data" / "em-harness").resolve()


def test_pointer_file_honors_xdg_config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert home.pointer_file() == tmp_path / "cfg" / "em-harness" / "home"


def test_synced_folder_lives_in_home():
    from pathlib import Path
    assert home.synced_folder(Path("/x/Dropbox (Acme)/notes")) == "Dropbox (Acme)"
    assert home.synced_folder(Path("/x/projects/notes")) is None
