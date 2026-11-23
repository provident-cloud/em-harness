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
