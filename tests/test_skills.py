"""Lint every packaged skill: frontmatter, real `emh` commands, no machine paths."""
import contextlib
import io
import re
from pathlib import Path

import pytest

from em_harness import cli, doctor

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted((ROOT / "plugins" / "em-harness" / "skills").glob("*/SKILL.md"))


def _top_level_commands() -> set[str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        cli.main(["--help"])
    m = re.search(r"\{([a-z0-9_,-]+)\}", out.getvalue())
    assert m, "could not read subcommands from emh --help"
    return set(m.group(1).split(","))


COMMANDS = _top_level_commands()


def _frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "SKILL.md must start with a --- frontmatter block"
    return dict(re.findall(r"^(\w[\w-]*):\s*(.+)$", m.group(1), re.M))


def test_marketplace_points_at_plugin():
    assert (ROOT / ".claude-plugin" / "marketplace.json").is_file()
    assert (ROOT / "plugins" / "em-harness" / ".claude-plugin" / "plugin.json").is_file()


@pytest.mark.parametrize("path", SKILLS, ids=[p.parent.name for p in SKILLS])
def test_skill_lint(path):
    text = path.read_text()
    fm = _frontmatter(text)
    assert fm.get("name") == path.parent.name
    assert len(fm.get("description", "")) >= 40
    used = set(re.findall(r"(?<![\w-])emh\s+([a-z0-9][a-z0-9_-]*)", text))
    unknown = used - COMMANDS
    assert not unknown, f"unknown emh commands: {sorted(unknown)}"
    assert not re.search(r"(?:/Users/|/home/|~/)[\w.-]+", text), "no machine-specific paths"


@pytest.mark.parametrize("path", SKILLS, ids=[p.parent.name for p in SKILLS])
def test_skill_preflight_names_a_known_skill(path):
    """`emh doctor --for X` must name a skill doctor knows, or the preflight fails."""
    for name in re.findall(r"emh doctor --for ([a-z0-9-]+)", path.read_text()):
        assert name in doctor.SKILL_SOURCES, f"doctor has no sources for {name!r}"


@pytest.mark.parametrize("path", SKILLS, ids=[p.parent.name for p in SKILLS])
def test_skill_is_thin(path):
    assert len(path.read_text().splitlines()) <= 200, "skills stay thin; logic belongs in the engine"


COMMAND_FILES = sorted((ROOT / "plugins" / "em-harness" / "commands").glob("*.md"))
SKILL_NAMES = {p.parent.name for p in SKILLS}


@pytest.mark.parametrize("path", COMMAND_FILES, ids=[p.stem for p in COMMAND_FILES])
def test_command_alias_lint(path):
    """Commands are thin aliases: a description, a named skill that exists, no logic."""
    text = path.read_text()
    fm = _frontmatter(text)
    assert len(fm.get("description", "")) >= 20
    named = set(re.findall(r"\bthe ([a-z]+(?:-[a-z]+)*) skill\b", text))
    assert named <= SKILL_NAMES, f"alias names a skill that does not exist: {sorted(named - SKILL_NAMES)}"
    assert len(text.splitlines()) <= 20
