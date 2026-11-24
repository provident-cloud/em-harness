"""`emh ritual capture <kickoff|sync|wrapup> --file outcomes.md`: meeting outcomes into notes and delegations."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import home as homemod
from .. import rituals
from ..cliutil import emit, err, load_config, open_store, parse_as_of
from ..identity import Identity
from ..notes import delegations as dl
from ..notes import intake


def cmd_capture(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    except OSError as e:
        err(str(e))
        return 1
    h = homemod.resolve(args.home)
    identity = Identity(cfg.harness)
    try:
        with open_store(args) as conn:
            res = rituals.capture(h, conn, text, kind=args.ritual, now=parse_as_of(args.as_of),
                                  tz=cfg.harness.cadence.timezone, lookup=identity.lookup,
                                  default_due_business_days=cfg.harness.delegations.default_due_business_days,
                                  group=args.group, force=args.force, dry_run=args.dry_run)
    except rituals.CaptureError as e:
        for p in e.problems:
            err(p)
        print("nothing was recorded", file=sys.stderr)
        return 1
    except (intake.NoteError, dl.DelegationError, ValueError) as e:
        err(str(e))
        return 1
    for w in res["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    if args.json:
        emit(res, True)
        return 0
    verb = "would record" if args.dry_run else "recorded"
    for n in res["notes"]:
        extra = "".join(f" ({i})" for i in n["issues"] if i not in n["text"]) + (f"  [{', '.join(n['people'])}]" if n["people"] else "")
        print(f"note [{n['flag']}] {n['text'][:70]}{extra}")
    for d in res["delegations"]:
        if args.dry_run:
            print(f"delegate to {d['people'][0]}: {d['text'][:70]}" + (f" (due {d['due']})" if d["due"] else ""))
        else:
            print(f"delegated {d['id']} to {d['assignee_id']}: {d['action'][:60]} (due {d['due_date']:%a %b %d})")
    for s in res["skipped"]:
        print(f"skipped line {s['line']} ({s['reason']}): {s['text'][:60]}")
    print(f"\n{verb} {len(res['notes'])} note(s) and {len(res['delegations'])} delegation(s) from the {args.ritual}"
          + (f"; outcome list kept at {res['saved_to']}" if res.get("saved_to") else ""))
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("ritual", help="team rituals: record a meeting's approved outcomes")
    rsub = p.add_subparsers(dest="ritual_cmd", required=True)
    c = rsub.add_parser("capture", help="parse an approved outcome list into notes and delegations")
    c.add_argument("ritual", choices=rituals.KINDS)
    c.add_argument("--file", required=True, help="Markdown outcome list, or - for stdin")
    c.add_argument("--group", help="sync: the group the meeting was for (tagged on each note)")
    c.add_argument("--dry-run", action="store_true", help="show what would be recorded, write nothing")
    c.add_argument("--force", action="store_true", help="record a list that was already captured")
    c.add_argument("--as-of", help=argparse.SUPPRESS)
    c.add_argument("--json", action="store_true")
    c.set_defaults(fn=cmd_capture)
