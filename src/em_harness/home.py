"""Locate the instance home.

The engine repo holds code only. Config, the store, captured notes and private files
live in one instance directory per manager, resolved here and nowhere else.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_VAR = "EMH_HOME"

DENYLIST_TEMPLATE = """\
# Terms that must never appear in the engine repo: people, customers, channels,
# internal service names, company names. One per line, matched case-insensitively
# as whole words. This file lives in the instance home and is never committed.
"""


POINTER_NAME = "home"

_SYNC_PREFIXES = ("dropbox", "onedrive", "google drive", "googledrive")
_SYNC_NAMES = {"my drive", "shared drives", "mobile documents", "com~apple~clouddocs", "icloud drive",
               "cloudstorage", "box", "box sync", "pcloud drive", "sync"}


def config_dir() -> Path:
    """Where the engine keeps its own small settings (not instance data): the XDG config dir."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "em-harness"


def pointer_file() -> Path:
    """Holds the path of a non-default instance home chosen at setup, read when EMH_HOME is unset."""
    return config_dir() / POINTER_NAME


def read_pointer() -> Path | None:
    try:
        raw = pointer_file().read_text().strip()
    except OSError:
        return None
    return Path(raw).expanduser() if raw else None


def write_pointer(root: Path) -> Path:
    p = pointer_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{root}\n")
    return p


def clear_pointer() -> bool:
    try:
        pointer_file().unlink()
        return True
    except FileNotFoundError:
        return False


def synced_folder(path: Path) -> str | None:
    """The path component that looks like a cloud-sync root, if any. A heuristic:
    it knows the usual folder names, not every client."""
    for part in Path(path).expanduser().resolve().parts:
        low = part.lower()
        if low.startswith(_SYNC_PREFIXES) or low in _SYNC_NAMES:
            return part
    return None


def default_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "em-harness"


@dataclass(frozen=True)
class Home:
    root: Path

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def store(self) -> Path:
        return self.root / "store"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def private(self) -> Path:
        return self.root / "private"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def db_path(self) -> Path:
        return self.store / "harness.duckdb"

    @property
    def denylist(self) -> Path:
        return self.config / "denylist.txt"

    def dirs(self) -> list[Path]:
        return [self.config, self.store, self.data, self.private, self.backups]


def resolve(explicit: str | os.PathLike | None = None) -> Home:
    """--home, then $EMH_HOME, then the pointer file `emh setup --home` wrote, then the XDG default."""
    raw = explicit or os.environ.get(ENV_VAR)
    root = Path(raw).expanduser() if raw else (read_pointer() or default_home())
    return Home(root.resolve())


def enclosing_git_repo(path: Path) -> Path | None:
    """Return the work tree containing `path`, if any. Walks up without calling git."""
    for p in [path, *path.parents]:
        if (p / ".git").exists():
            return p
    return None


class HomeInsideRepo(RuntimeError):
    pass


def init(home: Home) -> list[Path]:
    """Create the instance layout. Refuses a home inside any git work tree, because
    instance data inside a repo is exactly how team data ends up committed."""
    repo = enclosing_git_repo(home.root)
    if repo is not None:
        raise HomeInsideRepo(
            f"instance home {home.root} is inside the git work tree {repo}; "
            f"choose a location outside any repo (set {ENV_VAR})"
        )
    created = []
    for d in home.dirs():
        if not d.exists():
            d.mkdir(parents=True)
            created.append(d)
    home.private.chmod(0o700)
    if not home.denylist.exists():
        home.denylist.write_text(DENYLIST_TEMPLATE)
        created.append(home.denylist)
    return created
