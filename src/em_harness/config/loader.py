"""Read and validate the instance config files.

harness.yaml is required. groups.yaml and repos.yaml are optional; a missing file
means "none configured". Errors carry the file name and a precise key path.
Warnings are problems a skill can work around (a former member still listed in a
group) and never stop a load.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import schema

HARNESS_FILE = "harness.yaml"
GROUPS_FILE = "groups.yaml"
REPOS_FILE = "repos.yaml"
FILES = (HARNESS_FILE, GROUPS_FILE, REPOS_FILE)


class ConfigError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


@dataclass
class Config:
    harness: schema.Harness
    groups: schema.Groups = field(default_factory=schema.Groups)
    repos: schema.Repos = field(default_factory=schema.Repos)
    warnings: list[str] = field(default_factory=list)
    root: Path | None = None


def _read_yaml(path: Path, errors: list[str]) -> Any:
    try:
        return yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" line {mark.line + 1}" if mark is not None else ""
        problem = getattr(e, "problem", None) or str(e)
        errors.append(f"{path.name}:{where}: invalid YAML: {problem}")
    return None


def _build_file(cls: type, path: Path, errors: list[str], required: bool) -> Any:
    if not path.exists():
        if required:
            errors.append(f"{path.name}: not found in {path.parent} (run `emh init --example` for a starting point)")
            return None
        return cls()
    before = len(errors)
    raw = _read_yaml(path, errors)
    if len(errors) > before:
        return None
    local = schema.Errors()
    obj = schema.build(cls, raw, "", local)
    errors.extend(f"{path.name}: {e}" for e in local)
    return obj


def _cross_check(harness: schema.Harness, groups: schema.Groups, errors: list[str], warnings: list[str]) -> None:
    """Group leads and members must be roster ids; former members only warn."""
    people = {p.id: p for p in harness.people()}
    for i, g in enumerate(groups.groups):
        refs = [(f"groups[{i}].leads.{k}", getattr(g.leads, k)) for k in ("primary", "secondary")]
        refs += [(f"groups[{i}].members[{j}]", m) for j, m in enumerate(g.members)]
        for where, ref in refs:
            if ref is None:
                continue
            p = people.get(ref)
            if p is None:
                errors.append(f"{GROUPS_FILE}: {where}: '{ref}' is not a roster id in {HARNESS_FILE}")
            elif isinstance(p, schema.Member) and not p.active:
                warnings.append(f"{GROUPS_FILE}: {where}: '{ref}' is a former member (left {p.left_on})")
    for i, m in enumerate(harness.team.members):
        if m.active and m.left_on is not None:
            warnings.append(f"{HARNESS_FILE}: team.members[{i}]: left_on is set but active is true")


def load(config_dir: Path) -> Config:
    """Load and validate every config file. Raises ConfigError listing all problems."""
    errors: list[str] = []
    harness = _build_file(schema.Harness, config_dir / HARNESS_FILE, errors, required=True)
    groups = _build_file(schema.Groups, config_dir / GROUPS_FILE, errors, required=False)
    repos = _build_file(schema.Repos, config_dir / REPOS_FILE, errors, required=False)
    warnings: list[str] = []
    if not errors:
        _cross_check(harness, groups, errors, warnings)
    if errors:
        raise ConfigError(errors)
    return Config(harness=harness, groups=groups, repos=repos, warnings=warnings, root=config_dir)


def validate(config_dir: Path) -> tuple[list[str], list[str]]:
    """(errors, warnings) without raising."""
    try:
        cfg = load(config_dir)
    except ConfigError as e:
        return e.errors, []
    return [], cfg.warnings


# --------------------------------------------------------------------------- plain views


def to_plain(obj: Any) -> Any:
    """Dataclasses -> JSON-safe dicts/lists, dates as ISO strings."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, list):
        return [to_plain(v) for v in obj]
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (dt.date, dt.datetime)):
        return obj.isoformat()
    return obj


def _split_key(dotted: str) -> list[str]:
    """`team.members[2].id` and `team.members.2.id` both -> [team, members, 2, id]."""
    return re.findall(r"[^.\[\]]+", dotted)


_MISSING = object()


def get(cfg: Config, dotted: str) -> Any:
    """Look up a dotted key. The first segment `groups` or `repos` reads those
    files; anything else reads harness.yaml. A list segment may be an index or the
    `id`/`key`/`name` of an element, e.g. `team.members.alice.handles.github`.

    Raises KeyError naming the first segment that did not resolve."""
    parts = _split_key(dotted)
    if not parts:
        raise KeyError(dotted)
    if parts[0] == "groups":
        node: Any = to_plain(cfg.groups)
        parts = parts[1:]
    elif parts[0] == "repos":
        node = to_plain(cfg.repos)
        parts = parts[1:]
    else:
        node = to_plain(cfg.harness)
    walked: list[str] = []
    for part in parts:
        walked.append(part)
        nxt: Any = _MISSING
        if isinstance(node, dict):
            nxt = node.get(part, _MISSING)
        elif isinstance(node, list):
            if part.lstrip("-").isdigit():
                i = int(part)
                if -len(node) <= i < len(node):
                    nxt = node[i]
            else:
                for item in node:
                    if isinstance(item, dict) and part in (item.get("id"), item.get("key"), item.get("name")):
                        nxt = item
                        break
        if nxt is _MISSING:
            raise KeyError(".".join(walked))
        node = nxt
    return node
