from pathlib import Path

import pytest
import yaml

from em_harness import cli, config

EXAMPLES = Path(__file__).resolve().parents[1] / "src" / "em_harness" / "examples" / "config"


@pytest.fixture(autouse=True)
def _isolated_config_dir(tmp_path_factory, monkeypatch):
    """Keep the real ~/.config/em-harness (the home pointer) out of every test."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))


@pytest.fixture
def example_home(tmp_path):
    """A throwaway instance home seeded with the example config."""
    home = tmp_path / "home"
    assert cli.main(["--home", str(home), "init", "--example"]) == 0
    return home


@pytest.fixture
def example_raw():
    """The example harness.yaml as a mutable dict."""
    return yaml.safe_load((EXAMPLES / "harness.yaml").read_text())


@pytest.fixture
def example_config():
    return config.load(EXAMPLES)


@pytest.fixture
def fake_registry(monkeypatch):
    """An isolated registry holding only the fake collectors, with fresh scripts."""
    from em_harness.collectors import registry

    import fake_collectors as fc

    monkeypatch.setattr(registry, "_REGISTRY", {})
    monkeypatch.setattr(fc.FakeCode, "plan", {})
    monkeypatch.setattr(fc.FakeCode, "seen", [])
    monkeypatch.setattr(fc.FakeCode, "on_fetch", None)
    monkeypatch.setattr(fc.FakeTracker, "rows", [])
    registry.register(fc.FakeCode)
    registry.register(fc.FakeTracker)
    return fc


def write_harness(home: Path, raw: dict) -> None:
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "config" / "harness.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
