"""`emh setup` and `emh self-update`: the Python half of scripts/bootstrap.sh."""
from __future__ import annotations

import argparse
import sys

from .. import home as homemod
from .. import setup as setupmod
from ..cliutil import emit, table


def _print_steps(steps: list[setupmod.Step]) -> int:
    for s in steps:
        print(f"[{s.status}]{' ' * (5 - len(s.status))}{s.message}",
              file=sys.stderr if s.status == "fail" else sys.stdout)
    return 1 if any(s.status == "fail" for s in steps) else 0


def cmd_setup(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    if args.check:
        checks = setupmod.install_checks(h, only=args.only, strict_search=args.only == "search")
        if args.json:
            emit([vars(c) for c in checks], True)
        else:
            table([("check", "status", "detail")] + [(c.name, c.status, c.detail) for c in checks])
        return 1 if any(c.status == "fail" for c in checks) else 0
    if args.pull_model:
        cfg = setupmod.search_config(h)
        return _print_steps([setupmod.pull_model(cfg)])
    return _print_steps(setupmod.ensure(h, explicit=args.home is not None))


def cmd_self_update(args: argparse.Namespace) -> int:
    return setupmod.self_update(out=lambda m: print(m, file=sys.stderr if m.startswith("ERROR") else sys.stdout))


def register(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("setup", help="create the instance home and store, pull the search model, or check the install")
    s.add_argument("--home", default=argparse.SUPPRESS,
                   help="instance home; a non-default one is remembered for later commands")
    s.add_argument("--check", action="store_true", help="check the install instead of fixing it (exit 1 on a failure)")
    s.add_argument("--only", choices=setupmod.ONLY, help="with --check: one group; search failures fail only here")
    s.add_argument("--pull-model", action="store_true", help="pull the configured embedding model (no-op when present)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_setup)

    u = sub.add_parser("self-update", help="git pull the clone emh runs from, then re-run bootstrap.sh --update")
    u.set_defaults(fn=cmd_self_update)
