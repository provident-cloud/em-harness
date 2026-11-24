"""Which local checkout a tracker item belongs to, and where its worktree goes.

repos.yaml lists checkouts with three kinds of rule, tried in this order across
all repos: `match_labels` (any label, case-insensitive), `match_projects` (glob on
the project name, case-insensitive), then `default_for_team` (the team key, or the
prefix of an item key like ENG-123). The first tier with a hit decides; the first
repo listed in that tier wins and any others are reported as also matching. No
hit means the caller asks a person.

Nothing here runs git. `plan()` only names the branch and worktree path a coding
agent should use, and the command that would create them.
"""
from __future__ import annotations

import fnmatch
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config.schema import RepoEntry, Repos

GUIDANCE = ("AGENTS.md", "CLAUDE.md", ".claude/skills")
BRANCH_TYPES = ("fix", "feat", "ops", "config", "chore", "docs")
_KEY = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)-(\d+)$")


class RepoMapError(ValueError):
    pass


@dataclass
class Issue:
    key: str | None = None
    labels: list[str] = field(default_factory=list)
    project: str | None = None
    team: str | None = None
    title: str | None = None
    in_store: bool = False


def team_from_key(key: str | None) -> str | None:
    m = _KEY.match(key or "")
    return m.group(1).upper() if m else None


def from_store(conn: Any, key: str) -> Issue | None:
    row = conn.execute(
        "SELECT key, labels, project, team_key, title FROM work_items WHERE upper(key) = upper(?) "
        "ORDER BY updated_at DESC NULLS LAST LIMIT 1", [key]).fetchone()
    if row is None:
        return None
    return Issue(key=row[0], labels=list(row[1] or []), project=row[2], team=row[3], title=row[4], in_store=True)


def _expand(path: str | None) -> Path | None:
    return Path(path).expanduser() if path else None


def _tiers(issue: Issue) -> list[tuple[str, Any]]:
    labels = {lbl.casefold() for lbl in issue.labels}
    project = (issue.project or "").casefold()
    team = (issue.team or team_from_key(issue.key) or "").casefold()

    def by_label(e: RepoEntry) -> str | None:
        return next((f"label:{lbl}" for lbl in e.match_labels if lbl.casefold() in labels), None)

    def by_project(e: RepoEntry) -> str | None:
        if not project:
            return None
        return next((f"project:{g}" for g in e.match_projects if fnmatch.fnmatchcase(project, g.casefold())), None)

    def by_team(e: RepoEntry) -> str | None:
        return f"team:{e.default_for_team}" if team and (e.default_for_team or "").casefold() == team else None

    return [("label", by_label), ("project", by_project), ("team", by_team)]


def match(repos: Repos, issue: Issue) -> dict[str, Any]:
    out: dict[str, Any] = {"issue": issue.key, "in_store": issue.in_store, "labels": issue.labels,
                           "project": issue.project, "team": issue.team or team_from_key(issue.key),
                           "repo": None, "path": None, "rule": None, "also_matched": []}
    for _, test in _tiers(issue):
        hits = [(name, rule) for name, e in repos.repos.items() if (rule := test(e))]
        if not hits:
            continue
        name, rule = hits[0]
        entry = repos.repos[name]
        path = _expand(entry.path)
        out.update(repo=name, rule=rule, also_matched=[n for n, _ in hits[1:]], base_branch=entry.base_branch,
                   path=str(path) if path else None, exists=bool(path and path.is_dir()),
                   guidance=[g for g in GUIDANCE if path and (path / g).exists()])
        return out
    return out


def branch_type(labels: list[str], roles: dict[str, str]) -> str:
    """fix for the bug label, ops for the operational one, chore for tech debt,
    else feat. Label names come from harness.yaml `labels` (semantic role -> name)."""
    have = {lbl.casefold() for lbl in labels}

    def role(r: str) -> bool:
        return (roles.get(r) or r).casefold() in have

    if role("bug"):
        return "fix"
    if role("operational"):
        return "ops"
    if role("tech_debt"):
        return "chore"
    return "feat"


def slugify(text: str | None, max_words: int = 6, max_len: int = 40) -> str:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())[:max_words]
    return "-".join(words)[:max_len].strip("-")


def worktree_path(entry: RepoEntry, key: str) -> Path:
    if entry.worktree_root:
        return Path(entry.worktree_root).expanduser() / key.lower()
    repo = _expand(entry.path)
    if repo is None:
        raise RepoMapError("the repo has no path in repos.yaml")
    return repo.parent / f"{repo.name}.worktrees" / key.lower()


def plan(repos: Repos, repo: str, issue: Issue, *, roles: dict[str, str], kind: str | None = None,
         slug: str | None = None) -> dict[str, Any]:
    if not issue.key or not _KEY.match(issue.key):
        raise RepoMapError(f"an item key like ENG-123 is needed, got {issue.key!r}")
    entry = repos.repos.get(repo)
    if entry is None:
        raise RepoMapError(f"no repo {repo!r} in repos.yaml")
    if entry.path is None:
        raise RepoMapError(f"repo {repo!r} has no path in repos.yaml")
    if kind is not None and kind not in BRANCH_TYPES:
        raise RepoMapError(f"--type must be one of {', '.join(BRANCH_TYPES)}")
    kind = kind or branch_type(issue.labels, roles)
    words = slugify(slug if slug is not None else issue.title)
    branch = f"{kind}/{issue.key}" + (f"-{words}" if words else "")
    repo_path = _expand(entry.path)
    wt = worktree_path(entry, issue.key)
    cmd = ["git", "-C", str(repo_path), "worktree", "add", "-b", branch, str(wt), entry.base_branch]
    return {"issue": issue.key, "repo": repo, "repo_path": str(repo_path), "base": entry.base_branch,
            "branch": branch, "worktree": str(wt), "worktree_exists": wt.exists(),
            "repo_exists": repo_path.is_dir(), "command": shlex.join(cmd)}
