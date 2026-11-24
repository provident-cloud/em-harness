"""Snapshot and restore the instance home.

A snapshot is a directory `<YYYYmmdd-HHMMSS>/` holding copies of `config/`,
`store/`, `data/` and `private/` plus a `backup.json` manifest. The store is
copied while this process holds DuckDB's write lock, after a checkpoint, so no
collector can be halfway through a write. File modes are preserved and every
snapshot directory is created owner-only, because it holds private notes.

The search index under `data/search-index/` is left out by default: it is
derived from everything else and `emh search index --rebuild` recreates it.

A home or backup directory inside a cloud-synced folder works, but copies team
data and 1:1 notes to a third party, so it is reported as a warning.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .home import Home, enclosing_git_repo

MANIFEST = "backup.json"
PARTS = ("config", "store", "data", "private")
DERIVED = ("search-index",)          # under data/, rebuilt on demand
SNAPSHOT_NAME = re.compile(r"^\d{8}-\d{6}(-\d+)?$")

_SYNC_PREFIXES = ("dropbox", "onedrive", "google drive", "googledrive")
_SYNC_NAMES = {"my drive", "shared drives", "mobile documents", "com~apple~clouddocs", "icloud drive",
               "cloudstorage", "box", "box sync", "pcloud drive", "sync"}


class BackupError(RuntimeError):
    pass


def synced_folder(path: Path) -> str | None:
    """The path component that looks like a cloud-sync root, if any. A heuristic:
    it knows the usual folder names, not every client."""
    for part in Path(path).expanduser().resolve().parts:
        low = part.lower()
        if low.startswith(_SYNC_PREFIXES) or low in _SYNC_NAMES:
            return part
    return None


def sync_warnings(home: Home, dest: Path | None = None) -> list[str]:
    out = []
    for label, path in (("instance home", home.root), ("backup directory", dest)):
        if path is None:
            continue
        hit = synced_folder(path)
        if hit:
            out.append(f"{label} {path} looks like it is inside a cloud-synced folder ({hit}); "
                       f"team data and 1:1 notes would leave this machine")
    return out


def _tree_size(root: Path) -> tuple[int, int]:
    files = size = 0
    for p in root.rglob("*"):
        if p.is_file():
            files += 1
            size += p.stat().st_size
    return files, size


def _copy_store(home: Home, dest: Path) -> str:
    from .storage import db

    src = home.store
    shutil.copytree(src, dest, copy_function=shutil.copy2,
                    ignore=lambda d, names: [n for n in names if Path(d) == src
                                             and (n == home.db_path.name or n.endswith(".wal"))])
    if not home.db_path.exists():
        return "no store"
    conn = db.connect(home.db_path)  # write lock: no other emh process writes while we copy
    try:
        conn.execute("CHECKPOINT")
        shutil.copy2(home.db_path, dest / home.db_path.name)
    finally:
        conn.close()
    return "checkpoint+copy under write lock"


def _unique_name(root: Path, now: datetime) -> str:
    base = now.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name, n = base, 0
    while (root / name).exists() or (root / f".{name}.partial").exists():
        n += 1
        name = f"{base}-{n}"
    return name


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def snapshots(dest_root: Path) -> list[Path]:
    """Our snapshot directories in `dest_root`, newest first. Only names we make and
    directories carrying a manifest qualify, so rotation never touches anything else."""
    if not dest_root.is_dir():
        return []
    found = [p for p in dest_root.iterdir()
             if p.is_dir() and SNAPSHOT_NAME.match(p.name) and (p / MANIFEST).is_file()]
    return sorted(found, key=lambda p: p.name, reverse=True)


def create(home: Home, *, dest_root: Path | None = None, keep: int | None = None,
           include_index: bool = False, now: datetime | None = None) -> dict[str, Any]:
    if not home.config.is_dir():
        raise BackupError(f"no instance home at {home.root}; nothing to back up")
    dest_root = (dest_root or home.backups).expanduser().resolve()
    for part in PARTS:
        if _inside(dest_root, home.root / part):
            raise BackupError(f"backup directory {dest_root} is inside {part}/ of the home it would copy")
    if not dest_root.exists():
        dest_root.mkdir(parents=True)
        dest_root.chmod(0o700)
    now = now or datetime.now(timezone.utc)
    name = _unique_name(dest_root, now)
    work = dest_root / f".{name}.partial"
    work.mkdir(mode=0o700)
    try:
        manifest: dict[str, Any] = {"created_at": now.astimezone(timezone.utc).isoformat(),
                                    "home": str(home.root), "emh_version": __version__,
                                    "parts": {}, "excluded": [], "store": "no store"}
        for part in PARTS:
            src = home.root / part
            if not src.exists():
                continue
            dst = work / part
            if part == "store":
                manifest["store"] = _copy_store(home, dst)
            elif part == "data":
                skip = set() if include_index else set(DERIVED)
                shutil.copytree(src, dst, copy_function=shutil.copy2,
                                ignore=lambda d, names: [n for n in names if Path(d) == src and n in skip])
                manifest["excluded"] = [f"data/{n}" for n in sorted(skip) if (src / n).exists()]
            else:
                shutil.copytree(src, dst, copy_function=shutil.copy2)
            dst.chmod(src.stat().st_mode & 0o777)
            files, size = _tree_size(dst)
            manifest["parts"][part] = {"files": files, "bytes": size}
        (work / MANIFEST).write_text(json.dumps(manifest, indent=2))
        final = dest_root / name
        os.replace(work, final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    removed = []
    if keep:
        for old in snapshots(dest_root)[keep:]:
            shutil.rmtree(old)
            removed.append(str(old))
    return {"path": str(final), "name": name, **manifest, "removed": removed,
            "warnings": sync_warnings(home, dest_root)}


def describe(dest_root: Path) -> list[dict[str, Any]]:
    out = []
    for p in snapshots(dest_root):
        m = json.loads((p / MANIFEST).read_text())
        out.append({"name": p.name, "path": str(p), "created_at": m.get("created_at"),
                    "bytes": sum(v.get("bytes", 0) for v in m.get("parts", {}).values()),
                    "parts": sorted(m.get("parts", {}))})
    return out


def restore(snapshot: Path, into: Path, *, force: bool = False) -> dict[str, Any]:
    snapshot = snapshot.expanduser().resolve()
    into = into.expanduser().resolve()
    if not (snapshot / MANIFEST).is_file():
        raise BackupError(f"{snapshot} is not a snapshot (no {MANIFEST})")
    repo = enclosing_git_repo(into)
    if repo is not None:
        raise BackupError(f"{into} is inside the git work tree {repo}; restore outside any repo")
    if into.exists() and any(into.iterdir()) and not force:
        raise BackupError(f"{into} is not empty; pass --force to replace its config, store, data and private")
    for part in PARTS:
        if _inside(snapshot, into / part):
            raise BackupError(f"the snapshot is inside {part}/ of the target; copy it elsewhere first")
    into.mkdir(parents=True, exist_ok=True)
    restored = []
    for part in PARTS:
        src = snapshot / part
        if not src.exists():
            continue
        dst = into / part
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, copy_function=shutil.copy2)
        dst.chmod(src.stat().st_mode & 0o777)
        restored.append(part)
    (into / "backups").mkdir(exist_ok=True)
    if (into / "private").exists():
        (into / "private").chmod(0o700)
    manifest = json.loads((snapshot / MANIFEST).read_text())
    return {"into": str(into), "from": str(snapshot), "restored": restored,
            "created_at": manifest.get("created_at"), "excluded": manifest.get("excluded", [])}
