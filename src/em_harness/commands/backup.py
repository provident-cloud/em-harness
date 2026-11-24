"""`emh backup [create|list|restore]`: snapshots of the instance home."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import backup as bk
from .. import home as homemod
from ..cliutil import emit, err, table
from ..storage.db import StoreLocked


def _dest(args, h: homemod.Home) -> Path:
    return Path(args.to).expanduser() if getattr(args, "to", None) else h.backups


def cmd_create(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    try:
        out = bk.create(h, dest_root=_dest(args, h), keep=args.keep or None, include_index=args.include_index)
    except (bk.BackupError, StoreLocked, OSError) as e:
        err(str(e))
        return 1
    for w in out["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    if args.json:
        emit(out, True)
        return 0
    size = sum(p["bytes"] for p in out["parts"].values())
    print(f"backup {out['path']} ({', '.join(out['parts'])}; {size / 1024:.0f} KiB; store: {out['store']})")
    for x in out["excluded"]:
        print(f"  left out {x} (derived; rebuild with `emh search index --rebuild`)")
    for r in out["removed"]:
        print(f"  rotated out {r}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    rows = bk.describe(_dest(args, h))
    if args.json:
        emit(rows, True)
        return 0
    if not rows:
        print(f"no snapshots in {_dest(args, h)}")
        return 0
    table([("name", "created", "KiB", "parts")] +
          [(r["name"], r["created_at"], f"{r['bytes'] / 1024:.0f}", ",".join(r["parts"])) for r in rows])
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    try:
        out = bk.restore(Path(args.snapshot), Path(args.into), force=args.force)
    except (bk.BackupError, OSError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(out, True)
    else:
        print(f"restored {', '.join(out['restored'])} from {out['from']} into {out['into']}")
        if out["excluded"]:
            print("  the search index was not in the snapshot; run `emh search index --rebuild` if you use it")
    return 0


def _create_options(p: argparse.ArgumentParser, suppress: bool) -> None:
    d = {"default": argparse.SUPPRESS} if suppress else {}
    p.add_argument("--to", help="parent directory for snapshots (default <home>/backups)", **d)
    p.add_argument("--keep", type=int, help="keep the newest N snapshots there; 0 keeps all (default 30)",
                   **(d or {"default": 30}))
    p.add_argument("--include-index", action="store_true", help="also copy the derived search index",
                   **({"default": argparse.SUPPRESS} if suppress else {}))
    p.add_argument("--json", action="store_true", **({"default": argparse.SUPPRESS} if suppress else {}))


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("backup", help="snapshot the instance home (default action: create)")
    _create_options(p, suppress=False)
    p.set_defaults(fn=cmd_create)
    s = p.add_subparsers(dest="backup_cmd")
    c = s.add_parser("create", help="take a snapshot now")
    _create_options(c, suppress=True)
    c.set_defaults(fn=cmd_create)
    ls = s.add_parser("list", help="snapshots in the backup directory, newest first")
    ls.add_argument("--to", default=argparse.SUPPRESS, help="the backup directory to list")
    ls.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ls.set_defaults(fn=cmd_list)
    r = s.add_parser("restore", help="copy a snapshot into a home (refuses a non-empty one without --force)")
    r.add_argument("snapshot", help="the snapshot directory")
    r.add_argument("--into", required=True, help="the instance home to restore into")
    r.add_argument("--force", action="store_true", help="replace config, store, data and private in a non-empty home")
    r.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    r.set_defaults(fn=cmd_restore)
