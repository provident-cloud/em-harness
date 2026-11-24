"""Skills and command aliases point at things that exist: doctor targets, contexts,
reference files and skill names; skills stay short."""
import re
from pathlib import Path

import pytest

from em_harness import doctor
from em_harness.commands.context import SKILLS as CONTEXTS

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "em-harness"
SKILLS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))
COMMANDS = sorted((PLUGIN / "commands").glob("*.md"))


@pytest.mark.parametrize("path", SKILLS, ids=[p.parent.name for p in SKILLS])
def test_skill_targets_exist(path):
    text = path.read_text()
    for target in re.findall(r"emh doctor --for ([\w-]+)", text):
        assert target in doctor.SKILL_SOURCES, f"doctor has no entry for {target!r}"
    for ctx in re.findall(r"emh context ([\w-]+)", text):
        assert ctx in CONTEXTS, f"no context {ctx!r}"
    for ref in re.findall(r"`(references/[\w./-]+\.md)`", text):
        assert (path.parent / ref).is_file(), f"missing {ref}"
    assert len(text.splitlines()) <= 200


@pytest.mark.parametrize("path", COMMANDS, ids=[p.stem for p in COMMANDS])
def test_command_aliases_name_real_skills(path):
    text = path.read_text()
    assert re.match(r"---\ndescription: .{20,}\n---\n", text)
    names = re.findall(r"the `([\w-]+)` skill", text)
    assert names, "an alias names the skill it runs"
    for n in names:
        assert (PLUGIN / "skills" / n / "SKILL.md").is_file(), f"no skill {n!r}"
    assert "$ARGUMENTS" in text
