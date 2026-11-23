from pathlib import Path

import pytest
import yaml

from em_harness import cli, config

EXAMPLES = Path(__file__).resolve().parents[1] / "src" / "em_harness" / "examples" / "config"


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


def write_harness(home: Path, raw: dict) -> None:
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "config" / "harness.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
