"""`emh` command line. The CLI is the primary interface; skills and the MCP server call it."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from . import home as homemod
from . import leakcheck


def _repo_root() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("ERROR: not inside a git work tree")
    return Path(out.stdout.strip())


def cmd_paths(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    print(f"home      {h.root}")
    for name in ("config", "store", "data", "private", "backups", "db_path", "denylist"):
        print(f"{name:<9} {getattr(h, name)}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    try:
        created = homemod.init(h)
    except homemod.HomeInsideRepo as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"instance home ready at {h.root}")
    for p in created:
        print(f"  created {p}")
    return 0


def cmd_leak_check(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    rules = leakcheck.load_rules(h.config)
    if args.path:
        findings, scope = leakcheck.scan_dir(Path(args.path), rules), f"directory {args.path}"
    elif args.message:
        findings, scope = leakcheck.scan_message(Path(args.message).read_text(), rules), "commit message"
    elif args.history:
        findings, scope = leakcheck.scan_history(_repo_root(), rules), "full history"
    else:
        findings = leakcheck.scan(_repo_root(), staged=args.staged, terms=rules)
        scope = "staged changes" if args.staged else "tracked files"
    layers = "patterns + instance rules" if rules else "patterns only (no instance denylist found)"
    blocking = [f for f in findings if not f.warn]
    warnings = [f for f in findings if f.warn]
    if args.summary:
        from collections import Counter
        by = Counter((f.rule, f.detail.lower()) for f in findings)
        for (rule, detail), n in by.most_common(args.summary):
            print(f"{n:6d}  {rule:<14} {detail}")
    else:
        for f in findings:
            print(f, file=sys.stderr)
    if blocking:
        print(f"\nleak-check: {len(blocking)} blocking, {len(warnings)} warning(s) in {scope} [{layers}]", file=sys.stderr)
        return 1
    print(f"leak-check: clean ({scope}, {layers}; {len(warnings)} warning(s))")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="emh")
    p.add_argument("--home", help=f"instance home (default: ${homemod.ENV_VAR} or XDG data dir)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("paths", help="show where the instance lives").set_defaults(fn=cmd_paths)
    sub.add_parser("init", help="create the instance home").set_defaults(fn=cmd_init)
    lc = sub.add_parser("leak-check", help="refuse instance data or identifying text in the repo")
    mode = lc.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="check the staged diff (pre-commit)")
    mode.add_argument("--path", help="check any directory, git or not")
    mode.add_argument("--message", help="check a commit message file (commit-msg hook)")
    mode.add_argument("--history", action="store_true", help="check every blob, message, author and ref (pre-push)")
    lc.add_argument("--summary", type=int, metavar="N", help="print the N most frequent hits instead of every line")
    lc.set_defaults(fn=cmd_leak_check)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
